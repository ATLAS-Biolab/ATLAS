import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { createApp, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import SkillsView from "@/views/SkillsView.vue";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

async function flushUi(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
    await nextTick();
  }
}

it("renders per-layer skill counts alongside the primary pill install button aligned with ModelsView", async () => {
  vi.useFakeTimers();
  const pinia = createPinia();
  useAuthStore(pinia).setSession("test-session", "alice");

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/skills", component: SkillsView },
      { path: "/skills/:skillId", component: { template: "<div />" } },
    ],
  });
  await router.push("/skills");
  await router.isReady();

  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.startsWith("/api/resources/skills")) {
      return new Response(
        JSON.stringify({
          items: [
            {
              skill_id: "sk_u1",
              name: "Personal Alpha",
              description: "User skill 1",
              version: "1.0.0",
              priority: 0,
              forked_from: null,
              layer: "user",
              tags: [],
              enabled: true,
            },
            {
              skill_id: "sk_u2",
              name: "Personal Beta",
              description: "User skill 2",
              version: "1.0.0",
              priority: 0,
              forked_from: null,
              layer: "user",
              tags: [],
              enabled: true,
            },
            {
              skill_id: "plat-active",
              name: "Platform Active",
              description: "Enabled platform skill",
              version: "1.0.0",
              priority: 0,
              forked_from: null,
              layer: "platform",
              tags: [],
              global_enabled: true,
              enabled: true,
            },
            {
              skill_id: "plat-disabled",
              name: "Platform Hidden",
              description: "Globally disabled platform skill",
              version: "1.0.0",
              priority: 0,
              forked_from: null,
              layer: "platform",
              tags: [],
              global_enabled: false,
              enabled: false,
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.startsWith("/api/resources/community/skills")) {
      const hasQuery = url.includes("q=");
      return new Response(
        JSON.stringify({
          items: hasQuery
            ? []
            : [
                {
                  skill_id: "sk_c1",
                  name: "Community Tool",
                  description: "Shared skill",
                  version: "1.0.0",
                  priority: 0,
                  forked_from: null,
                  layer: "community",
                  tags: [],
                },
              ],
          total: hasQuery ? 0 : 3,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.startsWith("/api/resources/community/publish-requests")) {
      return new Response(JSON.stringify({ items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ items: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });

  const host = document.createElement("div");
  document.body.appendChild(host);
  const app = createApp(SkillsView);
  app.use(pinia);
  app.use(router);
  app.mount(host);
  await flushUi();

  const headerActions = host.querySelector(".pagehead-row .pagehead-actions");
  expect(headerActions).not.toBeNull();

  const stats = Array.from(headerActions!.querySelectorAll(".minirow .m")).map((el) => ({
    value: el.querySelector(".v")?.textContent?.trim(),
    label: el.querySelector(".l")?.textContent?.trim(),
  }));
  // 2 user + 1 active platform (globally disabled excluded) + 3 community = 6 total
  expect(stats).toEqual([
    { value: "6", label: t("portal.skills.filterAll") },
    { value: "2", label: t("portal.skills.layerUser") },
    { value: "1", label: t("portal.skills.layerPlatform") },
    { value: "3", label: t("portal.skills.layerCommunity") },
  ]);

  const installBtn = headerActions!.querySelector<HTMLButtonElement>("button.btn.primary.pill");
  expect(installBtn).not.toBeNull();
  expect(installBtn?.textContent?.trim()).toBe(t("portal.skills.installTitle"));
  // Matches ModelsView primary header CTA (no plus icon inside the pill button).
  expect(installBtn?.querySelector("svg")).toBeNull();

  // Search query should filter cards without distorting the header layer counts.
  const searchInput = host.querySelector<HTMLInputElement>(".sk-toolbar input");
  expect(searchInput).not.toBeNull();
  searchInput!.value = "NonExistentQuery";
  searchInput!.dispatchEvent(new Event("input"));
  await vi.advanceTimersByTimeAsync(300);
  await flushUi();

  const statsAfterSearch = Array.from(headerActions!.querySelectorAll(".minirow .m .v")).map(
    (el) => el.textContent?.trim(),
  );
  expect(statsAfterSearch).toEqual(["6", "2", "1", "3"]);
  expect(fetchMock).toHaveBeenCalled();

  app.unmount();
});
