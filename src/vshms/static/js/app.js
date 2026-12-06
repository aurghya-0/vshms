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

// ---- Lookup lists ----------------------------------------------------------------------------
// The list under a lookup box (role=combobox, aria-controls=the list). Its rows are role=option.
function optionsOf(box) {
  const list = document.getElementById(box.getAttribute("aria-controls"));
  return list ? Array.from(list.querySelectorAll('[role="option"]')) : [];
}
function activeOption(box) {
  return optionsOf(box).find((o) => o.classList.contains("is-active"));
}
function highlight(box, option) {
  optionsOf(box).forEach((o) => {
    o.classList.toggle("is-active", o === option);
    o.setAttribute("aria-selected", o === option ? "true" : "false");
  });
  if (option) {
    if (!option.id) option.id = `${box.id}-opt-${optionsOf(box).indexOf(option)}`;
    box.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  } else {
    box.removeAttribute("aria-activedescendant");
  }
}
function closeLookup(box) {
  if (!box) return;
  const list = document.getElementById(box.getAttribute("aria-controls"));
  if (list) list.innerHTML = "";
  box.setAttribute("aria-expanded", "false");
  box.removeAttribute("aria-activedescendant");
}
// Keys in a lookup box. Returns true if the key was used.
function lookupKey(e, box) {
  const options = optionsOf(box);
  const at = options.indexOf(activeOption(box));
  const step = { ArrowDown: 1, ArrowUp: -1, PageDown: 5, PageUp: -5 }[e.key];
  if (step && options.length) {
    e.preventDefault();
    highlight(box, options[Math.min(Math.max(at + step, 0), options.length - 1)]);
    return true;
  }
  if (e.key === "Home" && e.ctrlKey && options.length) {
    e.preventDefault();
    highlight(box, options[0]);
    return true;
  }
  if (e.key !== "Enter" || e.altKey || e.ctrlKey) return false;
  e.preventDefault();
  const chosen = options[at] || options[0];
  if (chosen) {
    chosen.click();
  } else if (!box.value.trim() && box.dataset.emptyEnter) {
    // Enter on an empty lookup ends the list of lines and moves on, as Tally does.
    const next = Array.from(document.querySelectorAll(box.dataset.emptyEnter))
      .find((x) => x.offsetParent !== null && !x.disabled);
    if (next) next.focus();
  }
  return true;
}
// A fresh list: highlight its first row, so Enter takes the best match.
document.addEventListener("htmx:afterSwap", (e) => {
  const list = e.detail.target;
  if (!list || list.getAttribute("role") !== "listbox") return;
  const box = document.querySelector(`[aria-controls="${list.id}"]`);
  if (!box) return;
  const options = optionsOf(box);
  box.setAttribute("aria-expanded", options.length ? "true" : "false");
  highlight(box, options[0] || null);
});
// After a pick adds a line, the cursor goes where the box says (data-then-focus: the new line's
// quantity), once the lines have been redrawn.
let thenFocus = "";
document.addEventListener("click", (e) => {
  const option = e.target.closest && e.target.closest('[role="option"]');
  const list = option && option.closest('[role="listbox"]');
  const box = list && document.querySelector(`[aria-controls="${list.id}"]`);
  thenFocus = (box && box.dataset.thenFocus) || "";
}, true);
document.addEventListener("htmx:afterSettle", () => {
  if (!thenFocus) return;
  const found = document.querySelectorAll(thenFocus);
  const target = found[found.length - 1];
  if (!target) return;
  thenFocus = "";
  target.focus();
  if (target.select) target.select();
});
document.addEventListener("mouseover", (e) => {
  const option = e.target.closest && e.target.closest('[role="option"]');
  const list = option && option.closest('[role="listbox"]');
  const box = list && document.querySelector(`[aria-controls="${list.id}"]`);
  if (box) highlight(box, option);
});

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
      document.addEventListener("focusin", (e) => {
        const row = e.target.closest && e.target.closest("#bill-lines tbody tr");
        if (row) this.lastLine = row;
      });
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

    // A screen's small boxes (Set MRP, Write off...): one open at a time, by name.
    dialog: "",
    dialogData: {},
    openDialog(name, data = {}) {
      this.dialogData = data;
      this.dialog = name;
      // Once it shows, the cursor goes to the field marked autofocus, or the first field.
      // (Alpine shows the box on a later frame, so wait until it is on screen.)
      const focusIn = (tries) => {
        const box = document.querySelector(`.dialog[data-dialog="${name}"]`);
        if (!box || this.dialog !== name) return;
        if (!box.getClientRects().length) {
          if (tries < 20) requestAnimationFrame(() => focusIn(tries + 1));
          return;
        }
        const field = box.querySelector('[autofocus], input:not([type="hidden"]), select, textarea');
        if (field) field.focus();
      };
      requestAnimationFrame(() => focusIn(0));
    },
    // A box about the chosen list row (Alt+X Void line): the row's data-<name> attributes go to
    // the box. With no row chosen, the last row is chosen first; the box says which line it is.
    rowDialog(name, row = null) {
      const grid = document.querySelector("#main table.listgrid");
      if (!row && grid) {
        const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest("tbody tr");
        row = (focused && grid.contains(focused) && focused) || grid.querySelector('tbody tr[aria-selected="true"]');
        if (!row) {
          const rows = gridRows(grid).filter((r) => r.dataset[name]);
          row = rows[rows.length - 1];
          if (row) selectRow(row);
        }
      }
      if (!row || !row.dataset[name]) return;
      this.openDialog(name, { ...row.dataset });
    },

    // Alt+D on the counter: take off the line the cursor is on (or was last on).
    lastLine: null,
    removeLine() {
      const here = document.activeElement && document.activeElement.closest("#bill-lines tbody tr");
      const row = here || (this.lastLine && this.lastLine.isConnected ? this.lastLine : null);
      const button = row && row.querySelector("[data-remove]");
      if (!button) return;
      button.click();
      this.lastLine = null;
      const search = document.getElementById("svc-q");
      if (search) search.focus();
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
      const box = el && el.closest && el.closest(".dialog form");
      if (box) {
        box.requestSubmit(); // a box accepts itself, not the screen behind it
        return true;
      }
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

      // A lookup box (medicine, item, service): the cursor stays in it while the arrow keys
      // move the highlight down the list, and Enter takes the highlighted row.
      if (el.getAttribute && el.getAttribute("role") === "combobox" && lookupKey(e, el)) return;
      if (inSuggest && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        // Reached the list with Tab or the mouse: go back to the box and move from there.
        const box = document.querySelector(`[aria-controls="${inSuggest.id}"]`);
        if (box) {
          e.preventDefault();
          box.focus();
          lookupKey(e, box);
        }
        return;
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
          } else if (inSuggest || (el.getAttribute("role") === "combobox" && optionsOf(el).length)) {
            const box = inSuggest ? document.querySelector(`[aria-controls="${inSuggest.id}"]`) : el;
            closeLookup(box);
            if (box) box.focus();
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
  if (el.dataset.enterTo) {
    // A line's last field (the counter's quantity): Enter takes the next line, back in the lookup.
    const to = document.getElementById(el.dataset.enterTo);
    if (to) {
      e.preventDefault();
      to.focus(); // leaving a changed field sends the change, as a click elsewhere would
      return;
    }
  }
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

// Up and down in a column of line fields (quantities) move to the same field on the next line.
document.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const el = e.target;
  if (!(el instanceof HTMLInputElement) || !("colNav" in el.dataset)) return;
  const cell = el.closest("td");
  const row = cell && cell.closest("tr");
  const other = row && (e.key === "ArrowDown" ? row.nextElementSibling : row.previousElementSibling);
  const target = other && other.cells[cell.cellIndex] && other.cells[cell.cellIndex].querySelector("input[data-col-nav]");
  if (!target) return;
  e.preventDefault();
  target.focus(); // a changed quantity refreshes the lines; the cursor is put back below
  target.select();
});

// When a part of the screen is refreshed around the cursor (the lines after a quantity
// changes), put the cursor back in the same field of the new copy.
let refocus = null;
document.addEventListener("htmx:beforeSwap", (e) => {
  const target = e.detail.target;
  const el = document.activeElement;
  refocus = null;
  if (!target || !target.id || !el || !el.name || !target.contains(el)) return;
  const same = Array.from(target.querySelectorAll(`[name="${el.name}"]`));
  refocus = { id: target.id, name: el.name, index: same.indexOf(el) };
});
document.addEventListener("htmx:afterSettle", () => {
  if (!refocus) return;
  const r = refocus;
  refocus = null;
  const box = document.getElementById(r.id);
  const el = box && box.querySelectorAll(`[name="${r.name}"]`)[r.index];
  if (el && document.activeElement !== el) {
    el.focus();
    if (el.select) el.select();
  }
});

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

// ---- List grids -------------------------------------------------------------------------------
// Every list table on a screen behaves like a program's list: click or the arrow keys choose a
// row, Enter or a double-click opens it, a column heading sorts, typing a letter jumps to the
// next row starting with it, and right-click (or the menu key, or Shift+F10) shows what can be
// done with the row. A row opens the first link in it, or its data-href. Tables in forms (lines
// being typed) are not lists. Returning to a list puts the cursor back on the row last opened.
const thisScreen = () => window.location.pathname + window.location.search;

function rowHref(row) {
  if (row.dataset.href) return row.dataset.href;
  const link = row.querySelector("a[href]");
  return link ? link.getAttribute("href") : "";
}
function gridRows(table) {
  return Array.from(table.tBodies).flatMap((b) => Array.from(b.rows)).filter((r) => r.offsetParent !== null);
}
function selectRow(row, focus = true) {
  const table = row.closest("table");
  gridRows(table).forEach((r) => {
    r.tabIndex = r === row ? 0 : -1;
    r.setAttribute("aria-selected", r === row ? "true" : "false");
  });
  if (focus) row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
}
function openRow(row) {
  const href = rowHref(row);
  if (!href) return;
  sessionStorage.setItem(`vshms.row.${thisScreen()}`, href);
  window.location.assign(href);
}

// Sorting: numbers, money, DD-MM-YYYY dates and MM/YY expiries sort by value, the rest as text.
function sortKey(cell) {
  // As shown: "1200" above "60 packs" reads as "1200 60 packs", not "120060".
  const text = (cell.dataset.sort || cell.innerText).trim().replace(/\s+/g, " ");
  let m = text.match(/^(\d{2})-(\d{2})-(\d{4})/);
  if (m) return Number(m[3] + m[2] + m[1]);
  m = text.match(/^(\d{2})\/(\d{2})(?!\d)/);
  if (m) return Number(m[2] + m[1]);
  m = text.match(/^[−-]?\s*₹?\s*[\d,]+(\.\d+)?/);
  if (m) return Number(m[0].replace(/[₹,\s]/g, "").replace("−", "-"));
  return text;
}
function sortBy(table, col, dir, remember = true) {
  const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest("tr");
  const heads = Array.from(table.tHead.rows[0].cells);
  heads.forEach((h, i) => (i === col ? h.setAttribute("aria-sort", dir > 0 ? "ascending" : "descending") : h.removeAttribute("aria-sort")));
  Array.from(table.tBodies).forEach((body) => {
    const rows = Array.from(body.rows);
    const keys = new Map(rows.map((r) => [r, r.cells[col] ? sortKey(r.cells[col]) : ""]));
    const numeric = rows.every((r) => typeof keys.get(r) === "number" || keys.get(r) === "");
    rows.sort((a, b) => {
      const x = keys.get(a);
      const y = keys.get(b);
      if (numeric) return ((x === "" ? -Infinity : x) - (y === "" ? -Infinity : y)) * dir;
      return String(x).localeCompare(String(y), undefined, { numeric: true, sensitivity: "base" }) * dir;
    });
    rows.forEach((r) => body.appendChild(r));
  });
  if (focused && table.contains(focused)) selectRow(focused); // moving a row drops the cursor
  if (remember) localStorage.setItem(`vshms.sort.${window.location.pathname}.${table.dataset.grid}`, `${col}:${dir}`);
}

function setUpGrids(root) {
  const tables = Array.from(root.querySelectorAll("#main table.table")).filter(
    (t) => !t.closest("form") && !t.matches("[data-no-grid], .lines") && !t.dataset.grid && t.tHead && t.tBodies.length,
  );
  tables.forEach((table) => {
    const all = Array.from(document.querySelectorAll("#main table[data-grid]"));
    table.dataset.grid = String(all.length);
    table.classList.add("listgrid");
    const rows = gridRows(table);
    rows.forEach((r) => (r.tabIndex = -1));
    // Group rows (merged cells) would be scattered by sorting, so such tables keep their order.
    // A ledger (data-no-sort) keeps its date order: its running balance only reads that way.
    if (rows.length > 1 && !table.hasAttribute("data-no-sort") && !table.querySelector("tbody [colspan], tbody [rowspan]")) {
      Array.from(table.tHead.rows[0].cells).forEach((h, col) => {
        if (!h.textContent.trim() || h.hasAttribute("data-no-sort")) return;
        h.classList.add("sortable");
        h.title = h.title || document.body.dataset.sortHint || "";
        h.addEventListener("click", () => sortBy(table, col, h.getAttribute("aria-sort") === "ascending" ? -1 : 1));
      });
      const saved = localStorage.getItem(`vshms.sort.${window.location.pathname}.${table.dataset.grid}`);
      if (saved) {
        const [col, dir] = saved.split(":").map(Number);
        if (table.tHead.rows[0].cells[col]) sortBy(table, col, dir, false);
      }
    }
    const first = gridRows(table)[0];
    if (first) first.tabIndex = 0;
  });
  // Coming back from a row: the cursor goes back onto it.
  const back = sessionStorage.getItem(`vshms.row.${thisScreen()}`);
  if (back) {
    const row = Array.from(document.querySelectorAll("#main table.listgrid tbody tr")).find((r) => rowHref(r) === back);
    if (row) selectRow(row);
  }
}
document.addEventListener("DOMContentLoaded", () => setUpGrids(document));
document.addEventListener("htmx:afterSettle", (e) => setUpGrids(e.detail.elt.closest ? e.detail.elt.closest("#main") || document : document));

document.addEventListener("click", (e) => {
  const row = e.target.closest && e.target.closest("table.listgrid tbody tr");
  if (row && !e.target.closest("a, button, input, select, textarea, summary")) selectRow(row);
});
document.addEventListener("dblclick", (e) => {
  const row = e.target.closest && e.target.closest("table.listgrid tbody tr");
  if (row && !e.target.closest("button, input, select, textarea, summary")) openRow(row);
});
document.addEventListener("keydown", (e) => {
  const el = e.target;
  // Down from a search box above a list goes into the list.
  if (e.key === "ArrowDown" && el instanceof HTMLInputElement && el.type === "search" && el.getAttribute("role") !== "combobox") {
    const row = document.querySelector('#main table.listgrid tbody tr[tabindex="0"]');
    if (row) {
      e.preventDefault();
      selectRow(row);
    }
    return;
  }
  if (!(el instanceof HTMLTableRowElement) || !el.closest("table.listgrid")) return;
  const rows = gridRows(el.closest("table"));
  const at = rows.indexOf(el);
  const go = { ArrowDown: at + 1, ArrowUp: at - 1, PageDown: at + 10, PageUp: at - 10, Home: 0, End: rows.length - 1 }[e.key];
  if (go !== undefined && !e.altKey && !e.ctrlKey) {
    e.preventDefault();
    if (e.key === "ArrowUp" && at === 0) {
      const search = document.querySelector('#main input[type="search"]');
      if (search) search.focus(); // back up into the search box
      return;
    }
    selectRow(rows[Math.min(Math.max(go, 0), rows.length - 1)]);
  } else if (e.key === "Enter" && !e.altKey && !e.ctrlKey) {
    e.preventDefault();
    openRow(el);
  } else if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) {
    e.preventDefault();
    e.stopPropagation();
    const box = el.getBoundingClientRect();
    rowMenu(el, box.left + 24, box.bottom);
  } else if (e.key.length === 1 && /\S/.test(e.key) && !e.altKey && !e.ctrlKey && !e.metaKey) {
    // Type-ahead: the next row whose first column starts with this letter.
    const letter = e.key.toLocaleLowerCase();
    const order = rows.slice(at + 1).concat(rows.slice(0, at + 1));
    const next = order.find((r) => r.cells[0] && r.cells[0].textContent.trim().toLocaleLowerCase().startsWith(letter));
    if (next) {
      e.preventDefault();
      selectRow(next);
    }
  }
});

// The right-click menu of a list row: Open, then whatever the row's own links and buttons do.
function rowMenu(row, x, y) {
  closeRowMenu();
  const actions = [];
  const href = rowHref(row);
  if (href) actions.push({ label: document.body.dataset.openWord || "Open", run: () => openRow(row), keys: "Enter" });
  row.querySelectorAll("a[href], button:not([disabled]), summary").forEach((el) => {
    const label = (el.getAttribute("aria-label") || el.textContent).trim().replace(/\s+/g, " ");
    if (!label || (el.tagName === "A" && el.getAttribute("href") === href)) return;
    if (actions.some((a) => a.label === label)) return;
    actions.push({ label, run: () => (el.tagName === "A" ? window.location.assign(el.getAttribute("href")) : el.click()) });
  });
  if (!actions.length) return;
  selectRow(row);
  const menu = document.createElement("div");
  menu.className = "ctxmenu";
  menu.setAttribute("role", "menu");
  actions.forEach((a, i) => {
    const item = document.createElement("button");
    item.type = "button";
    item.setAttribute("role", "menuitem");
    item.tabIndex = -1;
    item.innerHTML = "<span></span>" + (a.keys ? `<kbd>${a.keys}</kbd>` : "");
    item.firstChild.textContent = a.label;
    if (i === 0) item.classList.add("ctxmenu__default");
    item.addEventListener("click", () => {
      closeRowMenu(false);
      a.run();
    });
    menu.appendChild(item);
  });
  menu.addEventListener("keydown", (e) => {
    const items = Array.from(menu.querySelectorAll("button"));
    const at = items.indexOf(document.activeElement);
    e.stopPropagation(); // Esc closes this menu, not the screen
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
    } else if (e.key === "Escape" || e.key === "Tab") {
      e.preventDefault();
      closeRowMenu();
    }
  });
  document.body.appendChild(menu);
  const room = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(x, window.innerWidth - room.width - 8)}px`;
  menu.style.top = `${Math.min(y, window.innerHeight - room.height - 8)}px`;
  menu.querySelector("button").focus();
  menu.returnTo = row;
}
function closeRowMenu(refocus = true) {
  const menu = document.querySelector(".ctxmenu");
  if (!menu) return;
  menu.remove();
  if (refocus && menu.returnTo && menu.returnTo.isConnected) menu.returnTo.focus();
}
document.addEventListener("contextmenu", (e) => {
  const row = e.target.closest && e.target.closest("table.listgrid tbody tr");
  if (!row || e.target.closest("input, textarea")) return;
  e.preventDefault();
  rowMenu(row, e.clientX, e.clientY);
});
document.addEventListener("mousedown", (e) => {
  if (!(e.target.closest && e.target.closest(".ctxmenu"))) closeRowMenu(false);
});
window.addEventListener("blur", () => closeRowMenu(false));

// ---- Yes/No before a step that cannot be taken back --------------------------------------------
// A form with data-ask="Discharge this patient?" asks first, in the Yes/No box (Y or N).
document.addEventListener("submit", async (e) => {
  const form = e.target;
  if (!(form instanceof HTMLFormElement) || !form.dataset.ask) return;
  if (form.dataset.asked) {
    delete form.dataset.asked;
    return;
  }
  e.preventDefault();
  e.stopImmediatePropagation();
  const shell = window.Alpine && Alpine.$data(document.body);
  if (!shell || !(await shell.ask(form.dataset.ask))) return;
  form.dataset.asked = "1";
  form.requestSubmit(e.submitter || undefined);
}, true);

// ---- Where the cursor starts, and what Ctrl+A will press ----------------------------------
// As in Tally, a list opens with the gold bar on its first line, and the main menu on its
// first item. A screen whose cursor is already in a field keeps it there: the first line is
// marked, and Down from the search box moves onto it.
function startOnFirstLine() {
  const typing = document.activeElement && document.activeElement !== document.body;
  const item = document.querySelector("#main .gateway [data-key]");
  if (item && !typing) {
    item.focus();
    return;
  }
  const table = document.querySelector("#main table.listgrid");
  if (!table || table.querySelector('tbody tr[aria-selected="true"]')) return;
  const first = gridRows(table)[0];
  if (first && rowHref(first)) selectRow(first, !typing);
}
// The button Ctrl+A presses shows the key, as the boxes' OK buttons do. Where the screen
// has an F5 key, Ctrl+A presses that instead, so nothing is marked.
function markAcceptButtons(root) {
  if (document.querySelector('.keybar [data-key="F5"]')) return;
  root.querySelectorAll("#main form").forEach((form) => {
    if (form.closest(".dialog")) return;
    const button = form.querySelector('[type="submit"].btn--primary');
    if (!button || button.querySelector("kbd")) return;
    const kbd = document.createElement("kbd");
    kbd.className = "kbd";
    kbd.textContent = "Ctrl+A";
    button.appendChild(kbd);
  });
}
document.addEventListener("DOMContentLoaded", () => {
  startOnFirstLine();
  markAcceptButtons(document);
});

// ---- The IPD bill from the tariff card (templates/tariff/new.html) ---------------------------
// Room charges follow the room and the days (counted by the server, by the hospital's rule);
// extras are found by typing. The sums shown here are a guide: the server prices the bill again.
document.addEventListener("alpine:init", () => {
  Alpine.data("stayBill", () => ({
    card: { rooms: [], roomCharges: [], extras: [], gst: { limit: 0, bp: 0 } },
    unitWords: {},
    room: "",
    days: 0,
    stay: [], // [{id, days, first}] from the server, one per room of the stay
    daysProblem: "",
    asked: 0, // the latest days question; older answers are dropped
    lines: [],
    moves: [],
    q: "",
    pick: 0,
    discount: "",
    doctors: [],
    doctor: "",
    doctorOpen: false,
    doctorPick: 0,

    init() {
      const form = this.$el;
      this.card = JSON.parse(form.dataset.card);
      this.unitWords = JSON.parse(form.dataset.unitWords || "{}");
      this.doctors = JSON.parse(form.dataset.doctors || "[]");
      this.doctor = form.querySelector("#doctor").getAttribute("value") || "";
      this.room = form.querySelector("#room_id").value;
      this.discount = form.querySelector("#discount").value;
      const saved = form.dataset.lines ? JSON.parse(form.dataset.lines) : [];
      const moves = form.dataset.moves ? JSON.parse(form.dataset.moves) : [];
      this.moves = moves.map((m, i) => ({ key: i + 1, room: m.room, day: m.day, time: m.time }));
      this.countDays().then(() => {
        if (saved.length) this.lines = saved.map((s) => this.restore(s));
        else this.rebuild();
      });
    },
    roomName(id) {
      return this.card.rooms.find((r) => r.id === id)?.name || "";
    },
    // A line sent back with a problem: priced again from the card, as it was typed.
    restore(s) {
      const roomCharge = this.card.roomCharges.find((c) => c.id === s.charge);
      if (roomCharge) return { ...this.roomLine(roomCharge, s.room || this.room, 0), qty: s.qty };
      const extra = this.card.extras.find((c) => c.id === s.charge);
      if (extra) return { ...this.extraLine(extra), qty: s.qty };
      return { charge: "other", name: s.name, unit: "use", qty: s.qty, rate: null, rateText: s.rate, other: true };
    },
    // A date is only asked about once its year is whole: typing 2026 passes through 0002.
    whole(day) {
      return /^(19|20)\d\d-\d\d-\d\d$/.test(day || "");
    },
    async countDays() {
      const r = this.$refs;
      if (!this.whole(r.inDay.value) || !this.whole(r.outDay.value)) {
        this.days = 0;
        this.stay = [];
        return false;
      }
      const query = new URLSearchParams({ room_id: this.room, in_day: r.inDay.value, in_time: r.inTime.value, out_day: r.outDay.value, out_time: r.outTime.value });
      for (const m of this.moves) {
        if (!m.room || !this.whole(m.day)) continue;
        query.append("move_room", m.room);
        query.append("move_day", m.day);
        query.append("move_time", m.time || "");
      }
      const asked = ++this.asked;
      try {
        const answer = await (await fetch(`/ipd-bills/days?${query}`)).json();
        if (asked !== this.asked) return false; // a newer question is on its way
        this.days = answer.days;
        this.stay = answer.rooms || [];
        this.daysProblem = answer.problem || "";
        return !answer.problem;
      } catch {
        this.daysProblem = "";
        return false;
      }
    },
    async changed() {
      const before = this.days;
      if (!(await this.countDays())) return; // keep the lines until the dates make sense
      this.rebuild();
      // Day-charged extras that followed the days follow them still.
      this.lines.forEach((l) => {
        if (!l.roomId && l.unit === "day" && Number(l.qty) === Math.max(before, 1)) l.qty = Math.max(this.days, 1);
      });
    },
    roomLine(c, roomId, days, first = true, several = false) {
      const qty = c.unit === "stay" ? (first ? 1 : 0) : days;
      const name = several && c.unit !== "stay" ? `${c.name} (${this.roomName(roomId)})` : c.name;
      const room = this.card.rooms.find((r) => r.id === roomId);
      return { charge: c.id, name, unit: c.unit, qty, auto: qty, rate: c.rates[roomId], rent: c.rent, roomId, icu: !!room?.icu };
    },
    extraLine(e) {
      return { charge: e.id, name: e.name, unit: e.unit, qty: e.unit === "day" ? Math.max(this.days, 1) : 1, rate: e.rate, roomId: "" };
    },
    // Room lines from the rooms of the stay; a quantity changed by hand is kept.
    rebuild() {
      const stay = this.stay.length ? this.stay : [{ id: this.room, days: Math.max(this.days, 1), first: true }];
      const several = stay.length > 1;
      const old = new Map(this.lines.filter((l) => l.roomId).map((l) => [`${l.charge}|${l.roomId}`, l]));
      const rooms = [];
      for (const part of stay) {
        for (const c of this.card.roomCharges) {
          if (c.rates[part.id] == null) continue;
          const line = this.roomLine(c, part.id, part.days, part.first, several);
          if (line.qty === 0) continue;
          const was = old.get(`${c.id}|${part.id}`);
          if (was && Number(was.qty) !== was.auto) line.qty = was.qty;
          rooms.push(line);
        }
      }
      this.lines = [...rooms, ...this.lines.filter((l) => !l.roomId)];
    },
    addMove() {
      const last = this.moves.length ? this.moves[this.moves.length - 1].room : this.room;
      const other = this.card.rooms.find((r) => r.id !== last);
      this.moves.push({ key: Date.now(), room: other ? other.id : last, day: "", time: "10:00" });
      this.$nextTick(() => {
        const selects = this.$root.querySelectorAll('[name="move_room"]');
        selects[selects.length - 1]?.focus();
      });
    },
    removeMove(i) {
      this.moves.splice(i, 1);
      this.changed();
    },
    get doctorMatches() {
      const q = this.doctor.trim().toLowerCase();
      if (!this.doctorOpen || !q) return [];
      return this.doctors.filter((d) => d.toLowerCase().includes(q) && d.toLowerCase() !== q).slice(0, 8);
    },
    chooseDoctor(name) {
      this.doctor = name;
      this.doctorOpen = false;
    },
    doctorKeys(e) {
      const list = this.doctorMatches;
      if (!list.length) return; // the name as typed stands; Enter moves on
      if (e.key === "ArrowDown") this.doctorPick = Math.min(this.doctorPick + 1, list.length - 1);
      else if (e.key === "ArrowUp") this.doctorPick = Math.max(this.doctorPick - 1, 0);
      else if (e.key === "Enter" && e.altKey === false && this.doctorPick >= 0) this.chooseDoctor(list[this.doctorPick]);
      else if (e.key === "Escape") this.doctorOpen = false;
      else return;
      e.preventDefault();
      e.stopPropagation();
    },
    get matches() {
      const q = this.q.trim().toLowerCase();
      if (!q) return [];
      return this.card.extras.filter((e) => e.name.toLowerCase().includes(q)).slice(0, 8);
    },
    add(extra) {
      const typed = this.q.trim();
      if (extra) this.lines.push(this.extraLine(extra));
      else if (typed) this.lines.push({ charge: "other", name: typed, unit: "use", qty: 1, rate: null, rateText: "", other: true, roomId: "" });
      else return;
      this.q = "";
      this.pick = 0;
      this.$nextTick(() => {
        const rows = this.$root.querySelectorAll("table.lines tbody tr");
        const field = rows[rows.length - 1]?.querySelector(extra ? ".qty" : '[name="line_rate"]');
        if (field) {
          field.focus();
          field.select();
        }
      });
    },
    keys(e) {
      const last = this.matches.length; // the "something else" choice
      if (e.key === "ArrowDown") this.pick = Math.min(this.pick + 1, last);
      else if (e.key === "ArrowUp") this.pick = Math.max(this.pick - 1, 0);
      else if (e.key === "Enter" && this.q.trim()) this.add(this.pick < last ? this.matches[this.pick] : null);
      else if (e.key === "Enter") document.getElementById("discount")?.focus(); // done adding
      else if (e.key === "Escape" && this.q) this.q = "";
      else {
        if (e.key.length === 1) this.pick = 0;
        return;
      }
      e.preventDefault();
      e.stopPropagation();
    },
    remove(i) {
      this.lines.splice(i, 1);
    },
    paise(text) {
      const n = Number(String(text ?? "").replace(/[₹,\s]/g, ""));
      return Number.isFinite(n) && n > 0 ? Math.round(n * 100) : 0;
    },
    amount(l) {
      const qty = Math.max(0, Math.floor(Number(l.qty) || 0));
      return qty * (l.other ? this.paise(l.rateText) : l.rate || 0);
    },
    money(p) {
      return (p / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    },
    get subtotal() {
      return this.lines.reduce((sum, l) => sum + this.amount(l), 0);
    },
    get discountPaise() {
      return Math.min(this.paise(this.discount), this.subtotal);
    },
    get gst() {
      const { limit, bp } = this.card.gst;
      return this.lines
        .filter((l) => l.rent && !l.icu && l.unit === "day" && l.rate > limit)
        .reduce((sum, l) => sum + Math.floor((this.amount(l) * bp + 5000) / 10000), 0);
    },
    get net() {
      return this.subtotal - this.discountPaise + this.gst;
    },
  }));
});
