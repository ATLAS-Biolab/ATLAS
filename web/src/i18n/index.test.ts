import { describe, expect, it, beforeEach, afterEach, vi } from "vitest";
import { createApp, h } from "vue";
import {
  DEFAULT_LOCALE,
  __resetLocaleForTests,
  locale,
  resolvePreference,
  setLocalePreference,
  t,
  tEnum,
} from "@/i18n";

import zhCN from "@/locales/zh-CN.json";
import enUS from "@/locales/en-US.json";

const STORAGE_KEY = "atlas.ui.locale";

function flattenKeys(node: Record<string, unknown>, prefix = ""): string[] {
  const keys: string[] = [];
  for (const [k, v] of Object.entries(node)) {
    const path = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) {
      keys.push(...flattenKeys(v as Record<string, unknown>, path));
    } else {
      keys.push(path);
    }
  }
  return keys;
}

function mount(component: Parameters<typeof h>[0]) {
  const root = document.createElement("div");
  document.body.appendChild(root);
  const app = createApp({ render: () => h(component) });
  app.mount(root);
  return { root, app };
}

describe("i18n locale preferences (I18N-3)", () => {
  beforeEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("round-trips the preference through localStorage", () => {
    setLocalePreference("en-US");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("en-US");
    expect(locale.value).toBe("en-US");

    __resetLocaleForTests();
    expect(locale.value).toBe("en-US");
  });

  it("falls back to the default locale for invalid stored values", () => {
    localStorage.setItem(STORAGE_KEY, "klingon");
    __resetLocaleForTests();
    expect(locale.value).toBe(DEFAULT_LOCALE);
  });

  it("resolves `system` from the browser languages", () => {
    const spy = vi.spyOn(navigator, "languages", "get");
    spy.mockReturnValue(["en-GB", "zh-CN"]);
    expect(resolvePreference("system")).toBe("en-US");
    spy.mockReturnValue(["zh-TW"]);
    expect(resolvePreference("system")).toBe("zh-CN");
    spy.mockReturnValue(["fr-FR"]);
    expect(resolvePreference("system")).toBe(DEFAULT_LOCALE);
    spy.mockRestore();
  });

  it("writes documentElement.lang on switch", () => {
    setLocalePreference("en-US");
    expect(document.documentElement.lang).toBe("en-US");
    setLocalePreference("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
  });

  it("escapes @ in skill requiresHint so vue-i18n does not treat them as linked messages", () => {
    setLocalePreference("zh-CN");
    expect(t("portal.skills.requiresHint")).toContain("@");
    setLocalePreference("en-US");
    expect(t("portal.skills.requiresHint")).toContain("@");
  });

  it("compiles every locale entry in zh-CN and en-US without message-compiler syntax errors", () => {
    const zhKeys = flattenKeys(zhCN as Record<string, unknown>);
    const enKeys = flattenKeys(enUS as Record<string, unknown>);
    expect(zhKeys).toEqual(enKeys);
    for (const loc of ["zh-CN", "en-US"] as const) {
      setLocalePreference(loc);
      for (const key of zhKeys) {
        expect(() => t(key, { n: 1 }), `${loc}:${key}`).not.toThrow();
      }
    }
  });

  it("translates the same key differently per locale", () => {
    setLocalePreference("zh-CN");
    const zh = t("common.confirm");
    setLocalePreference("en-US");
    const en = t("common.confirm");
    expect(zh).not.toBe(en);
    expect(en).toMatch(/^[\x20-\x7e]+$/);
  });

  it("applies plural forms for count keys", () => {
    setLocalePreference("en-US");
    expect(t("admin.agents.countTools", { n: 1 })).toBe("1 tool");
    expect(t("admin.agents.countTools", { n: 3 })).toBe("3 tools");
  });

  it("falls back to the raw value for unknown enum members", () => {
    setLocalePreference("en-US");
    expect(tEnum("enums.health", "ok")).toBe(t("enums.health.ok"));
    expect(tEnum("enums.health", "brand_new_state")).toBe("brand_new_state");
    expect(tEnum("enums.health", "brand_new_state", "—")).toBe("—");
    expect(tEnum("enums.health", null)).toBe("");
  });

  it("re-renders mounted components without app.use(i18n)", async () => {
    setLocalePreference("zh-CN");
    const Comp = { setup: () => () => h("span", t("common.confirm")) };
    const { root } = mount(Comp);
    const zh = root.textContent;

    setLocalePreference("en-US");
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(root.textContent).not.toBe(zh);
    expect(root.textContent).toBe(t("common.confirm"));
  });
});
