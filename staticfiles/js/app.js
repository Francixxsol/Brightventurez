/* BrightVenturez UI interactions — progressive enhancement only.
   Nothing here changes data or routes; every page still works without it. */
(function () {
  "use strict";

  var store = {
    get: function (k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* ignore */ } }
  };
  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* Small toast helper: bvToast("Copied") */
  window.bvToast = function (msg) {
    var host = document.querySelector(".toast-host");
    if (!host) { host = document.createElement("div"); host.className = "toast-host"; host.setAttribute("role", "status"); host.setAttribute("aria-live", "polite"); document.body.appendChild(host); }
    var t = document.createElement("div"); t.className = "toast"; t.textContent = msg; host.appendChild(t);
    setTimeout(function () { t.classList.add("out"); setTimeout(function () { t.remove(); }, 260); }, 2600);
  };

  document.addEventListener("DOMContentLoaded", function () {
    document.documentElement.classList.remove("no-js");

    /* ── Password show / hide ───────────────────────────────────── */
    document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
      var input = document.getElementById(btn.getAttribute("data-toggle-password"));
      if (!input) return;
      btn.addEventListener("click", function () {
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
        var use = btn.querySelector("use"); if (use) use.setAttribute("href", show ? "#i-eye-off" : "#i-eye");
      });
    });

    /* ── Theme toggle ───────────────────────────────────────────── */
    var root = document.documentElement;
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var current = root.getAttribute("data-theme");
        if (!current) {
          current = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
        }
        var next = current === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", next);
        store.set("bv-theme", next);
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", next === "dark" ? "#15173a" : "#3b3dbf");
      });
    });

    /* ── Account dropdown (keyboard + outside click) ────────────── */
    var trigger = document.getElementById("menuTrigger");
    var menu = document.getElementById("dropdownMenu");
    function setMenu(open) {
      if (!menu || !trigger) return;
      menu.classList.toggle("show", open);
      trigger.setAttribute("aria-expanded", open ? "true" : "false");
    }
    window.toggleMenu = function () { setMenu(!(menu && menu.classList.contains("show"))); };
    if (trigger && menu) {
      trigger.addEventListener("click", function (e) { e.stopPropagation(); window.toggleMenu(); });
      document.addEventListener("click", function (e) {
        if (!menu.contains(e.target) && e.target !== trigger) setMenu(false);
      });
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && menu.classList.contains("show")) { setMenu(false); trigger.focus(); }
      });
    }

    /* ── Messages: dismiss + auto-fade friendly ones ────────────── */
    document.querySelectorAll(".alert").forEach(function (a) {
      var x = a.querySelector(".alert__x");
      function close() {
        a.style.transition = "opacity .25s, transform .25s";
        a.style.opacity = "0"; a.style.transform = "translateY(-6px)";
        setTimeout(function () { a.remove(); }, 260);
      }
      if (x) x.addEventListener("click", close);
      if (a.classList.contains("info") || a.classList.contains("success")) setTimeout(close, 9000);
    });

    /* ── Loading state on submit (prevents double-taps) ─────────── */
    document.querySelectorAll("form").forEach(function (form) {
      if ((form.getAttribute("method") || "get").toLowerCase() === "get") return;
      var busy = false;
      form.addEventListener("submit", function (e) {
        if (busy) { e.preventDefault(); return; }
        busy = true;
        var btn = form.querySelector('button[type="submit"], button:not([type]), input[type="submit"]');
        if (btn) { btn.classList.add("loading"); btn.setAttribute("aria-busy", "true"); }
      });
      window.addEventListener("pageshow", function (ev) {
        if (ev.persisted) {
          busy = false;
          form.querySelectorAll(".loading").forEach(function (b) { b.classList.remove("loading"); b.removeAttribute("aria-busy"); b.disabled = false; });
        }
      });
    });

    /* ── Balance visibility toggle ──────────────────────────────── */
    var hiddenBal = store.get("bv-hide-balance") === "1";
    function applyBal() {
      document.querySelectorAll("[data-balance]").forEach(function (el) { el.classList.toggle("is-hidden", hiddenBal); });
      document.querySelectorAll("[data-toggle-balance]").forEach(function (b) {
        b.setAttribute("aria-pressed", hiddenBal ? "true" : "false");
        b.setAttribute("aria-label", hiddenBal ? "Show balance" : "Hide balance");
        var on = b.querySelector(".i-eye"), off = b.querySelector(".i-eye-off");
        if (on) on.style.display = hiddenBal ? "none" : "";
        if (off) off.style.display = hiddenBal ? "" : "none";
      });
    }
    document.querySelectorAll("[data-toggle-balance]").forEach(function (b) {
      b.addEventListener("click", function () { hiddenBal = !hiddenBal; store.set("bv-hide-balance", hiddenBal ? "1" : "0"); applyBal(); });
    });
    applyBal();

    /* ── Network picker (enhances an existing <select>) ─────────── */
    document.querySelectorAll("[data-net-picker]").forEach(function (box) {
      var select = document.getElementById(box.getAttribute("data-net-picker"));
      if (!select) return;
      var buttons = [];
      Array.prototype.forEach.call(select.options, function (opt) {
        if (!opt.value) return;
        var b = document.createElement("button");
        b.type = "button"; b.textContent = opt.textContent.trim(); b.setAttribute("aria-pressed", "false");
        b.addEventListener("click", function () {
          select.value = opt.value;
          select.dispatchEvent(new Event("change", { bubbles: true }));
        });
        box.appendChild(b); buttons.push([b, opt.value]);
      });
      function sync() { buttons.forEach(function (p) { p[0].setAttribute("aria-pressed", p[1] === select.value ? "true" : "false"); }); }
      select.addEventListener("change", sync);
      select.addEventListener("invalid", function (e) { e.preventDefault(); box.scrollIntoView({ block: "center", behavior: "smooth" }); if (buttons[0]) buttons[0][0].focus(); });
      select.classList.add("sr-only"); select.setAttribute("tabindex", "-1"); select.setAttribute("aria-hidden", "true");
      box.hidden = false; sync();
    });

    /* ── Quick amount chips ─────────────────────────────────────── */
    document.querySelectorAll("[data-amount-chips]").forEach(function (box) {
      var input = document.getElementById(box.getAttribute("data-amount-chips"));
      if (!input) return;
      (box.getAttribute("data-values") || "").split(",").forEach(function (v) {
        v = v.trim(); if (!v) return;
        var b = document.createElement("button");
        b.type = "button"; b.textContent = "₦" + Number(v).toLocaleString("en-NG");
        b.addEventListener("click", function () { input.value = v; input.dispatchEvent(new Event("input", { bubbles: true })); input.focus(); });
        box.appendChild(b);
      });
    });

    /* ── Reveal on scroll ───────────────────────────────────────── */
    var reveals = document.querySelectorAll(".reveal");
    if ("IntersectionObserver" in window && !reduceMotion) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) { if (en.isIntersecting) { en.target.classList.add("in"); io.unobserve(en.target); } });
      }, { threshold: .12 });
      reveals.forEach(function (el) { io.observe(el); });
    } else {
      reveals.forEach(function (el) { el.classList.add("in"); });
    }

    /* ── Reviews carousel: drag to scroll + gentle autoplay ─────── */
    var car = document.getElementById("reviewsCarousel");
    if (car) {
      var isDown = false, startX = 0, scrollLeft = 0, paused = false;
      car.addEventListener("mousedown", function (e) { isDown = true; car.style.cursor = "grabbing"; startX = e.pageX - car.offsetLeft; scrollLeft = car.scrollLeft; });
      ["mouseleave", "mouseup"].forEach(function (ev) { car.addEventListener(ev, function () { isDown = false; car.style.cursor = ""; }); });
      car.addEventListener("mousemove", function (e) {
        if (!isDown) return; e.preventDefault();
        car.scrollLeft = scrollLeft - (e.pageX - car.offsetLeft - startX) * 1.6;
      });
      ["mouseenter", "focusin", "touchstart"].forEach(function (ev) { car.addEventListener(ev, function () { paused = true; }, { passive: true }); });
      ["mouseleave", "focusout", "touchend"].forEach(function (ev) { car.addEventListener(ev, function () { paused = false; }, { passive: true }); });
      if (!reduceMotion) {
        setInterval(function () {
          if (paused || document.hidden) return;
          var step = (car.firstElementChild ? car.firstElementChild.offsetWidth : 220) + 12;
          if (car.scrollLeft + car.clientWidth >= car.scrollWidth - 8) car.scrollTo({ left: 0, behavior: "smooth" });
          else car.scrollBy({ left: step, behavior: "smooth" });
        }, 3500);
      }
    }
  });
})();
