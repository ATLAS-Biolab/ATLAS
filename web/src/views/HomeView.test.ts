import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import HomeView from "./HomeView.vue";
import { takeHomeHandoff } from "@/lib/homeDraft";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

async function flush() {
  await nextTick();
  await Promise.resolve();
}

async function mountHome(signedIn = false) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  if (signedIn) {
    useAuthStore(pinia).setSession("session_abcdefghij", "alice", "csrf", "user");
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: HomeView },
      { path: "/login", component: { template: "<div>login</div>" } },
      { path: "/assistant", component: { template: "<div>assistant</div>" } },
    ],
  });
  app = createApp({ render: () => h(HomeView) });
  app.use(pinia);
  app.use(router);
  await router.push("/");
  await router.isReady();
  app.mount(root);
  await flush();
  return { router, root };
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  sessionStorage.clear();
  localStorage.clear();
  __resetLocaleForTests();
});

describe("HomeView", () => {
  it("sends guests to login with a stashed draft", async () => {
    setLocalePreference("zh-CN");
    const { router, root: el } = await mountHome();
    const textarea = el.querySelector("textarea") as HTMLTextAreaElement;
    textarea.value = "梳理研究假设";
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
    await flush();
    (el.querySelector(".send") as HTMLButtonElement).click();
    await vi.waitUntil(() => router.currentRoute.value.path === "/login");
    expect(takeHomeHandoff()).toBe("梳理研究假设");
    expect(router.currentRoute.value.path).toBe("/login");
    expect(router.currentRoute.value.query.next).toBe("/assistant");
  });

  it("sends signed-in users to the assistant with the draft", async () => {
    setLocalePreference("zh-CN");
    const { router, root: el } = await mountHome(true);
    const chip = el.querySelector(".chip") as HTMLButtonElement | null;
    expect(chip?.textContent).toContain("热岛");
    chip?.click();
    await vi.waitUntil(() => router.currentRoute.value.path === "/assistant");
    expect(takeHomeHandoff()).toBe("为城市热岛研究设计文献检索式");
    expect(router.currentRoute.value.path).toBe("/assistant");
  });

  it("toggles the landing theme from the top-right switch", async () => {
    setLocalePreference("zh-CN");
    localStorage.setItem("atlas.ui.theme", "light");
    const { root: el } = await mountHome();
    const landing = el.querySelector(".atlas-landing") as HTMLElement;
    const toggle = el.querySelector(".top-actions .theme-btn") as HTMLButtonElement;
    const before = landing.classList.contains("is-dark");
    toggle.click();
    await flush();
    expect(landing.classList.contains("is-dark")).toBe(!before);
    expect(localStorage.getItem("atlas.ui.theme")).toBe(before ? "light" : "dark");
  });

  it("opens the assistant thread from the CTA without a draft", async () => {
    setLocalePreference("zh-CN");
    const { router, root: el } = await mountHome(true);
    (el.querySelector(".cta .solid-btn") as HTMLButtonElement).click();
    await vi.waitUntil(() => router.currentRoute.value.path === "/assistant");
    expect(takeHomeHandoff()).toBe("");
  });

  it("presents the local workspace without hosted media or operator links", async () => {
    setLocalePreference("zh-CN");
    const { root: el } = await mountHome();
    expect(el.querySelector(".top-logo")?.getAttribute("src")).toMatch(/^\/logo/);
    expect(el.querySelector("video, [src^='http'], a[href^='http'], a[href^='mailto:']")).toBeNull();
    expect(el.querySelector(".foot-brand")?.textContent).toContain("开源科研智能体平台");
    expect(el.querySelectorAll("#toolbox .tool-card")).toHaveLength(3);
    expect(el.querySelector("#toolbox")?.textContent).toContain("复用研究方法");
  });

  it("keeps each headline glyph addressable while exposing the full text", async () => {
    setLocalePreference("zh-CN");
    const { root: el } = await mountHome();
    const headline = el.querySelector("h1.headline");
    expect(headline?.getAttribute("aria-label")).toBe("用 ATLAS 做研究");
    expect(headline?.querySelectorAll(".glyph")).toHaveLength(9);
  });

  it("keeps the document scrollable even after ChatView styles load", async () => {
    await import("./ChatView.vue");
    await mountHome();
    expect(document.querySelector(".atlas-landing")).toBeTruthy();
    for (const node of [document.documentElement, document.body]) {
      expect(getComputedStyle(node).overflowY).not.toBe("hidden");
    }
  }, 20_000);
});
