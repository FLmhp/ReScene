import { initSiteTheme } from "./theme";

export {};

initSiteTheme();

/* ---------- Lazy hero viewer ---------- */

const heroStage = document.querySelector<HTMLElement>("[data-hero-stage]");
const heroLoad = heroStage?.querySelector<HTMLAnchorElement>("[data-hero-load]");
if (heroStage && heroLoad) {
  let loading = false;
  heroLoad.addEventListener("click", async (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const src = heroStage.dataset.modelSrc;
    if (!src || loading) return;
    event.preventDefault();
    loading = true;
    const label = heroLoad.querySelector<HTMLElement>("[data-hero-load-label]");
    const original = label?.textContent ?? "";
    if (label) label.textContent = "正在加载场景…";
    heroLoad.setAttribute("aria-busy", "true");
    try {
      // A static import would ship React and the WebGL engine to every visitor.
      const { mountHeroViewer } = await import("./hero-viewer");
      mountHeroViewer(heroStage);
    } catch {
      heroLoad.removeAttribute("aria-busy");
      if (label) label.textContent = original;
      loading = false;
      window.location.assign(heroLoad.href);
    }
  });
}

/* ---------- Current section in the nav ---------- */

const navLinks = Array.from(
  document.querySelectorAll<HTMLAnchorElement>(".nav__links a[href^='#']"),
);
const navTargets = navLinks
  .map((link) => document.getElementById(link.hash.slice(1)))
  .filter((section): section is HTMLElement => section !== null);

const markCurrent = (id: string) => {
  for (const link of navLinks) {
    if (link.hash === `#${id}`) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
};

if (navTargets.length && typeof IntersectionObserver !== "undefined") {
  const observer = new IntersectionObserver(
    (entries) => {
      let visible: IntersectionObserverEntry | null = null;
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        if (!visible || entry.intersectionRatio > visible.intersectionRatio) visible = entry;
      }
      if (visible) markCurrent(visible.target.id);
    },
    { rootMargin: "-45% 0px -50% 0px", threshold: [0, 0.1, 0.5] },
  );
  for (const target of navTargets) observer.observe(target);
}
