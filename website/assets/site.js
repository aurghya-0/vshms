/* VSHMS website: small, dependency-free behaviour. Works without it; everything
   here only adds motion or the tour's tab switching. Honours reduced motion. */
(function () {
  "use strict";
  var doc = document.documentElement;
  doc.classList.add("js");
  var still = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function ready(fn) {
    if (document.readyState !== "loading") fn();
    else document.addEventListener("DOMContentLoaded", fn);
  }

  ready(function () {
    // The masthead darkens once the page has scrolled under it.
    var head = document.querySelector(".masthead");
    if (head) {
      var onScroll = function () { head.classList.toggle("is-stuck", window.scrollY > 8); };
      window.addEventListener("scroll", onScroll, { passive: true });
      onScroll();
    }

    // Sections settle in as they arrive; the register ticks its "Ready" marks in turn.
    var reveal = document.querySelectorAll(
      "main section > .wrap > h2, main section > .wrap > .prose, main .split > *, main .register-wrap, main .langs, main .steps > li, main .rate > *, main .feature > *, main .qa"
    );
    var rows = document.querySelectorAll(".register .status--ready");
    rows.forEach(function (el, i) { el.style.setProperty("--i", i); });
    var watched = Array.prototype.slice.call(reveal);
    var register = document.querySelector(".register");
    if (register) watched.push(register);
    var counters = document.querySelectorAll("[data-count]");

    if (still || !("IntersectionObserver" in window)) {
      watched.forEach(function (el) { el.classList.add("is-in"); });
    } else {
      watched.forEach(function (el) { if (el !== register) el.classList.add("reveal"); });
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (!e.isIntersecting) return;
          e.target.classList.add("is-in");
          io.unobserve(e.target);
        });
      }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
      watched.forEach(function (el) { io.observe(el); });

      // Numbers count up once, when first seen.
      var cio = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (!e.isIntersecting) return;
          cio.unobserve(e.target);
          countUp(e.target);
        });
      }, { threshold: 0.6 });
      counters.forEach(function (el) { cio.observe(el); });
    }

    function countUp(el) {
      var end = parseFloat(el.getAttribute("data-count"));
      var dec = parseInt(el.getAttribute("data-decimals") || "0", 10);
      var start = null, dur = 1100;
      function step(t) {
        if (start === null) start = t;
        var k = Math.min(1, (t - start) / dur);
        var eased = 1 - Math.pow(1 - k, 3);
        el.textContent = (end * eased).toFixed(dec);
        if (k < 1) requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    }

    tour();
    offline();
  });

  /* ---- The product tour: accessible tabs that play through on their own ---- */
  function tour() {
    var root = document.querySelector(".tour");
    if (!root) return;
    var tabs = Array.prototype.slice.call(root.querySelectorAll('[role="tab"]'));
    var ms = 6500, timer = null, playing = !still, seen = false;
    root.style.setProperty("--tour-ms", ms + "ms");

    function show(i, focus) {
      tabs.forEach(function (t, j) {
        var on = i === j;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        var panel = document.getElementById(t.getAttribute("aria-controls"));
        if (!panel) return;
        panel.hidden = !on;
        if (on && !still) {
          panel.classList.remove("is-entering");
          void panel.offsetWidth; // restart the entrance
          panel.classList.add("is-entering");
          typeIn(panel);
        }
      });
      if (focus) tabs[i].focus();
      // restart the time bar on the chosen tab
      tabs[i].querySelectorAll(".tour__time").forEach(function (bar) {
        bar.style.animation = "none"; void bar.offsetWidth; bar.style.animation = "";
      });
      schedule();
    }
    function current() {
      for (var i = 0; i < tabs.length; i++) if (tabs[i].getAttribute("aria-selected") === "true") return i;
      return 0;
    }
    function schedule() {
      clearTimeout(timer);
      if (!playing || !seen) return;
      timer = setTimeout(function () { show((current() + 1) % tabs.length, false); }, ms);
    }
    function stop() {
      playing = false;
      root.classList.remove("is-playing");
      clearTimeout(timer);
    }

    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { stop(); show(i, false); });
      t.addEventListener("keydown", function (e) {
        var n = tabs.length, to = null;
        if (e.key === "ArrowRight") to = (i + 1) % n;
        else if (e.key === "ArrowLeft") to = (i - 1 + n) % n;
        else if (e.key === "Home") to = 0;
        else if (e.key === "End") to = n - 1;
        if (to === null) return;
        e.preventDefault(); stop(); show(to, true);
      });
    });
    // Pause while someone is reading the screen.
    var app = root.querySelector(".app");
    [app, root.querySelector(".tour__tabs")].forEach(function (el) {
      if (!el) return;
      el.addEventListener("mouseenter", function () { clearTimeout(timer); root.classList.remove("is-playing"); });
      el.addEventListener("mouseleave", function () { if (playing) { root.classList.add("is-playing"); schedule(); } });
    });
    root.addEventListener("focusin", function () { if (playing) stop(); });

    if (playing && "IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (e.isIntersecting && !seen) {
            seen = true;
            root.classList.add("is-playing");
            show(current(), false);
          } else if (!e.isIntersecting) {
            clearTimeout(timer);
          } else if (playing) {
            schedule();
          }
        });
      }, { threshold: 0.35 });
      io.observe(app);
    }
  }

  function typeIn(panel) {
    panel.querySelectorAll(".typed").forEach(function (el) {
      var text = el.getAttribute("data-text") || el.textContent;
      var i = 0;
      el.textContent = "";
      el.classList.add("is-typing");
      var id = setInterval(function () {
        i += 1;
        el.textContent = text.slice(0, i);
        if (i >= text.length) { clearInterval(id); setTimeout(function () { el.classList.remove("is-typing"); }, 900); }
      }, 85);
    });
  }

  /* ---- The offline demonstration: the line drops, bills keep saving ---- */
  function offline() {
    var box = document.querySelector("[data-offline]");
    if (!box || still || !("IntersectionObserver" in window)) return;
    var state = box.querySelector(".offline__state");
    var log = box.querySelector(".offline__log");
    var amounts = ["300.00", "350.00", "1,200.00", "500.00", "650.00"];
    var n = 0, next = 123, tick = null;
    function step() {
      if (n === 1) { box.classList.add("is-down"); state.textContent = "Internet down: still working"; }
      if (n === 6) { box.classList.remove("is-down"); state.textContent = "Internet connected"; n = 0; }
      if (next > 199) next = 123;
      var li = document.createElement("li");
      li.className = "new";
      li.textContent = "R1/26-27/00" + next + " saved, ₹" + amounts[next % amounts.length];
      next += 1;
      log.appendChild(li);
      while (log.children.length > 3) log.removeChild(log.firstElementChild);
      n += 1;
    }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting && !tick) tick = setInterval(step, 1700);
        else if (!e.isIntersecting && tick) { clearInterval(tick); tick = null; }
      });
    }, { threshold: 0.5 });
    io.observe(box);
  }
})();
