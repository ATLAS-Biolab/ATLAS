import { nextTick } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

function mockMatchMedia(dark = false) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: dark && query.includes("dark"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
}

describe("useThemePreferences", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    document.getElementById("atlas-hljs-theme")?.remove();
    mockMatchMedia(false);
    vi.resetModules();
  });

  it("defaults to system and applies resolved theme", async () => {
    const { initThemePreferences, useThemePreferences } = await import("./useThemePreferences");
    initThemePreferences();
    const theme = useThemePreferences();
    expect(theme.mode.value).toBe("system");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("persists explicit dark mode", async () => {
    const { initThemePreferences, useThemePreferences } = await import("./useThemePreferences");
    initThemePreferences();
    const theme = useThemePreferences();
    theme.setMode("dark");
    await nextTick();
    expect(localStorage.getItem("atlas.ui.theme")).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});
