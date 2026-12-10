/**
 * Biaoshu Master — HeroUI Icon System & Motion Spring Physics Engine
 * Offline, zero-dependency implementation using Motion-compatible spring solver
 * (second-order damped harmonic oscillator) on top of Web Animations API.
 */
(function () {
  "use strict";

  const REDUCED_MOTION =
    typeof window !== "undefined" &&
    window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ── 1. Unified Lucide-style SVG Icon Registry ── */
  const ICON_PATHS = {
    brand:
      '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20"/><path d="M8 7h8"/><path d="M8 11h6"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    checkCircle:
      '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    alert:
      '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    alertTriangle:
      '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    sparkles:
      '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/>',
    fileText:
      '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    fileSpreadsheet:
      '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M8 13h2"/><path d="M14 13h2"/><path d="M8 17h2"/><path d="M14 17h2"/>',
    listTree:
      '<path d="M21 12h-8"/><path d="M21 6H8"/><path d="M21 18h-8"/><path d="M3 6v4c0 1.1.9 2 2 2h3"/><path d="M3 10v6c0 1.1.9 2 2 2h3"/>',
    image:
      '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
    penLine:
      '<path d="M12 20h9"/><path d="M16.376 3.622a1 1 0 0 1 3.002 3.002L7.368 18.635a2 2 0 0 1-.855.506l-2.872.838a.5.5 0 0 1-.62-.62l.838-2.872a2 2 0 0 1 .506-.854z"/>',
    sliders:
      '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/>',
    folder:
      '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
    file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
    plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
    arrowRight: '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>',
    rotateCcw:
      '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    panelLeftClose:
      '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m16 15-3-3 3-3"/>',
    panelLeftOpen:
      '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m14 9 3 3-3 3"/>',
    shieldCheck:
      '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
    merge:
      '<path d="m8 6 4-4 4 4"/><path d="M12 2v10.3a4 4 0 0 1-1.172 2.872L4 22"/><path d="m20 22-5-5"/>',
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    chevronDown: '<path d="m6 9 6 6 6-6"/>',
    chevronRight: '<path d="m9 18 6-6-6-6"/>',
    chevronLeft: '<path d="m15 18-6-6 6-6"/>',
    layers:
      '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    play: '<circle cx="12" cy="12" r="10"/><polygon points="10 8 16 12 10 16 10 8"/>',
    pause: '<circle cx="12" cy="12" r="10"/><line x1="10" x2="10" y1="15" y2="9"/><line x1="14" x2="14" y1="15" y2="9"/>',
    trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  };

  function svg(name, size = 16, className = "") {
    const inner = ICON_PATHS[name] || ICON_PATHS.info;
    const cls = className ? ` class="hero-icon ${className}"` : ' class="hero-icon"';
    return `<svg${cls} width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  }

  function hydrateIcons(root = document) {
    root.querySelectorAll("[data-icon]").forEach((node) => {
      const name = node.getAttribute("data-icon");
      const size = Number(node.getAttribute("data-icon-size") || 16);
      if (name && ICON_PATHS[name]) {
        node.innerHTML = svg(name, size);
      }
    });
  }

  /* ── 2. Motion-compatible Spring Physics Solver ── */
  const PRESETS = {
    snappy: { stiffness: 420, damping: 32, mass: 0.9 },
    gentle: { stiffness: 280, damping: 28, mass: 1.0 },
    pop: { stiffness: 460, damping: 24, mass: 0.85 },
    drawer: { stiffness: 340, damping: 34, mass: 1.0 },
  };

  function solveSpringProgress(preset) {
    const { stiffness = 320, damping = 28, mass = 1 } = preset || PRESETS.gentle;
    const dt = 1 / 60;
    const maxSteps = 90;
    let x = 0;
    let v = 0;
    const values = [0];
    for (let i = 1; i <= maxSteps; i += 1) {
      const force = -stiffness * (x - 1) - damping * v;
      const accel = force / mass;
      v += accel * dt;
      x += v * dt;
      values.push(x);
      if (i > 12 && Math.abs(1 - x) < 0.0012 && Math.abs(v) < 0.005) {
        values.push(1);
        break;
      }
    }
    if (values[values.length - 1] !== 1) values.push(1);
    const duration = Math.round(((values.length - 1) / 60) * 1000);
    return { values, duration: Math.max(180, Math.min(duration, 620)) };
  }

  function springAnimate(el, { fromY = 10, fromScale = 1, fromOpacity = 0, delay = 0, preset = PRESETS.gentle } = {}) {
    if (!el || typeof el.animate !== "function" || REDUCED_MOTION) return null;
    const { values, duration } = solveSpringProgress(preset);
    const keyframes = values.map((p) => {
      const y = fromY * (1 - p);
      const scale = fromScale + (1 - fromScale) * p;
      const opacity = Math.max(0, Math.min(1, fromOpacity + (1 - fromOpacity) * Math.min(1, p * 1.35)));
      return {
        transform: `translate3d(0, ${y.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`,
        opacity: Number(opacity.toFixed(3)),
      };
    });
    return el.animate(keyframes, {
      duration,
      delay,
      easing: "linear",
      fill: "both",
    });
  }

  function animateModalCard(modal) {
    if (!modal || modal.hidden || REDUCED_MOTION) return;
    const card = modal.querySelector(".modal-card, .success-card, .intake-card, .dialog, .rebalance-card");
    if (card) {
      springAnimate(card, {
        fromY: 14,
        fromScale: 0.95,
        fromOpacity: 0,
        preset: PRESETS.pop,
      });
    }
  }

  function staggerEntrance(selector, { maxItems = 8, stepMs = 36, fromY = 12 } = {}) {
    if (REDUCED_MOTION) return;
    const nodes = Array.from(document.querySelectorAll(selector)).filter((el) => !el.hidden);
    nodes.slice(0, maxItems).forEach((node, idx) => {
      springAnimate(node, {
        fromY,
        fromScale: 0.99,
        fromOpacity: 0,
        delay: idx * stepMs,
        preset: PRESETS.gentle,
      });
    });
  }

  function bindModalObserver() {
    if (REDUCED_MOTION || typeof MutationObserver === "undefined") return;
    const modalSelector = ".modal, .success-modal, .intake-modal, .dialog-backdrop";
    const observer = new MutationObserver((mutations) => {
      for (const m of mutations) {
        if (m.type === "attributes" && m.attributeName === "hidden") {
          const target = m.target;
          if (target.matches && target.matches(modalSelector) && !target.hidden) {
            animateModalCard(target);
          }
        }
      }
    });
    document.querySelectorAll(modalSelector).forEach((modal) => {
      observer.observe(modal, { attributes: true, attributeFilter: ["hidden"] });
      if (!modal.hidden) animateModalCard(modal);
    });
  }

  function bindMicroInteractions() {
    if (REDUCED_MOTION) return;
    document.addEventListener("pointerdown", (e) => {
      const btn = e.target.closest("button:not(:disabled)");
      if (!btn || btn.classList.contains("rebalance-handle")) return;
      btn.dataset.heroPressed = "1";
      btn.style.transform = "scale(0.972)";
    });
    const release = () => {
      document.querySelectorAll('[data-hero-pressed="1"]').forEach((btn) => {
        delete btn.dataset.heroPressed;
        btn.style.transform = "";
      });
    };
    window.addEventListener("pointerup", release, { passive: true });
    window.addEventListener("pointercancel", release, { passive: true });
  }

  function init() {
    hydrateIcons(document);
    bindModalObserver();
  }

  window.BiaoshuIcons = { svg, hydrate: hydrateIcons, paths: ICON_PATHS };
  window.BiaoshuMotion = {
    presets: PRESETS,
    spring: springAnimate,
    stagger: staggerEntrance,
    animateModal: animateModalCard,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
