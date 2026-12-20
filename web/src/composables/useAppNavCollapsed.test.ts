import { nextTick } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

const STORAGE_KEY = "atlas.app.nav.collapsed";

describe("useAppNavCollapsed", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.resetModules();
  });

  it("defaults to expanded", async () => {
    const { useAppNavCollapsed } = await import("./useAppNavCollapsed");
    const { collapsed } = useAppNavCollapsed();
    expect(collapsed.value).toBe(false);
  });

  it("restores persisted collapsed state", async () => {
    localStorage.setItem(STORAGE_KEY, "1");
    const { useAppNavCollapsed } = await import("./useAppNavCollapsed");
    const { collapsed } = useAppNavCollapsed();
    expect(collapsed.value).toBe(true);
  });

  it("toggles and persists", async () => {
    const { useAppNavCollapsed } = await import("./useAppNavCollapsed");
    const nav = useAppNavCollapsed();
    nav.toggleCollapsed();
    await nextTick();
    expect(nav.collapsed.value).toBe(true);
    expect(localStorage.getItem(STORAGE_KEY)).toBe("1");
    nav.toggleCollapsed();
    await nextTick();
    expect(nav.collapsed.value).toBe(false);
    expect(localStorage.getItem(STORAGE_KEY)).toBe("0");
  });
});