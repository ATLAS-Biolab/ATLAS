import { ref } from "vue";
import hljsLightUrl from "highlight.js/styles/github.min.css?url";
import hljsDarkUrl from "highlight.js/styles/github-dark.min.css?url";

const STORAGE_KEY = "atlas.ui.theme";
const HLJS_THEME_LINK_ID = "atlas-hljs-theme";

export type ThemeMode = "light" | "dark" | "system";
export type ResolvedTheme = "light" | "dark";

/** Light or dark after resolving "system" — for renderers that bake the palette in (mermaid). */
export const resolvedTheme = ref<ResolvedTheme>("light");

function readMode(): ThemeMode {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "system") return raw;
  } catch {
    /* ignore */
  }
  return "system";
}

function writeMode(mode: ThemeMode) {
  localStorage.setItem(STORAGE_KEY, mode);
}

function resolveTheme(mode: ThemeMode): ResolvedTheme {
  if (mode === "light" || mode === "dark") return mode;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function applyHljsTheme(resolved: ResolvedTheme) {
  if (typeof document === "undefined") return;
  let link = document.getElementById(HLJS_THEME_LINK_ID) as HTMLLinkElement | null;
  if (!link) {
    link = document.createElement("link");
    link.id = HLJS_THEME_LINK_ID;
    link.rel = "stylesheet";
    document.head.appendChild(link);
  }
  link.href = resolved === "dark" ? hljsDarkUrl : hljsLightUrl;
}

function applyTheme(mode: ThemeMode) {
  const resolved = resolveTheme(mode);
  document.documentElement.dataset.theme = resolved;
  applyHljsTheme(resolved);
  resolvedTheme.value = resolved;
}

const mode = ref<ThemeMode>(readMode());
let mediaQuery: MediaQueryList | null = null;
let mediaHandler: ((event: MediaQueryListEvent) => void) | null = null;
let initialized = false;

function ensureSystemListener() {
  if (typeof window === "undefined") return;
  if (!mediaQuery) {
    mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
  }
  if (mediaHandler) return;
  mediaHandler = () => {
    if (mode.value === "system") applyTheme("system");
  };
  mediaQuery.addEventListener("change", mediaHandler);
}

export function initThemePreferences() {
  if (initialized || typeof window === "undefined") return;
  initialized = true;
  applyTheme(mode.value);
  ensureSystemListener();
}

export function useThemePreferences() {
  if (typeof window !== "undefined" && !initialized) {
    initThemePreferences();
  }

  function setMode(next: ThemeMode) {
    mode.value = next;
    writeMode(next);
    applyTheme(next);
  }

  const resolved = () => resolveTheme(mode.value);

  return {
    mode,
    resolved,
    setMode,
  };
}
