const PRELOAD_KEY = "atlas.frontend-preload-reload";

/** 已打开的页面在动态脚本加载失败时整页刷新一次，避免停在失效的旧文件名上。 */
export function installFrontendFreshness(): void {
  if (!import.meta.env.PROD) return;
  let recovered = false;
  try {
    recovered = sessionStorage.getItem(PRELOAD_KEY) === "1";
    if (recovered) sessionStorage.removeItem(PRELOAD_KEY);
  } catch {
    recovered = false;
  }
  window.addEventListener("vite:preloadError", (event) => {
    event.preventDefault();
    if (recovered) return;
    try {
      sessionStorage.setItem(PRELOAD_KEY, "1");
    } catch {
      return;
    }
    window.location.reload();
  });
}
