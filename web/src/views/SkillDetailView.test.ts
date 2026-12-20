import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { createApp, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import SkillDetailView from "@/views/SkillDetailView.vue";

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

async function flushUi(rounds = 8) {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
    await nextTick();
  }
}

it("renders user skill whole-package revisions, companion diffs, and executes two-step rollback", async () => {
  const pinia = createPinia();
  useAuthStore(pinia).setSession("test-session", "alice");

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/skills", component: { template: "<div />" } },
      { path: "/skills/:id", component: SkillDetailView },
    ],
  });
  await router.push("/skills/sk_demo12345678?layer=user");
  await router.isReady();

  let rolledBack = false;
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();

    if (url.startsWith("/api/resources/skills/sk_demo12345678/revisions/rev1/rollback") && method === "POST") {
      rolledBack = true;
      return new Response(
        JSON.stringify({
          skill: {
            skill_id: "sk_demo12345678",
            name: "Tea Break Planner",
            version: "0.1.2",
            description: "Plan coffee and tea breaks",
          },
          revision_id: "rev3",
          restored_from_revision_id: "rev1",
          restored_from_version: "0.1.0",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.startsWith("/api/resources/skills/sk_demo12345678/revisions/rev1/diff")) {
      return new Response(
        JSON.stringify({
          revision: {
            revision_id: "rev1",
            skill_id: "sk_demo12345678",
            version: "0.1.0",
            package_digest: "aaaaaaaa11111111",
            source: "skill_publish",
            note: "Initial release",
            created_at: "2026-11-30T07:00:00+00:00",
            is_current: false,
          },
          from_version: "0.1.0",
          to_version: "0.1.1",
          from_content: "---\nname: Tea Break Planner\nversion: 0.1.0\n---\nBody v1\n",
          to_content: "---\nname: Tea Break Planner\nversion: 0.1.1\n---\nBody v2\n",
          diff_text: "--- a/SKILL.md\n+++ b/SKILL.md\n-Body v1\n+Body v2\n",
          companions_added: ["references/new.md"],
          companions_removed: ["scripts/old.py"],
          companions_modified: ["scripts/plan.py"],
          companion_diffs: [
            {
              path: "scripts/plan.py",
              diff_text: "--- scripts/plan.py@v0.1.0\n+++ scripts/plan.py@v0.1.1\n-print('v1')\n+print('v2')\n",
              truncated: false,
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.startsWith("/api/resources/skills/sk_demo12345678/revisions/rev3/diff")) {
      return new Response(
        JSON.stringify({
          revision: {
            revision_id: "rev3",
            skill_id: "sk_demo12345678",
            version: "0.1.2",
            package_digest: "cccccccc33333333",
            source: "rollback",
            note: "回滚至 v0.1.0",
            created_at: "2026-11-30T07:10:00+00:00",
            is_current: true,
          },
          from_version: "0.1.2",
          to_version: "0.1.2",
          from_content: "---\nname: Tea Break Planner\nversion: 0.1.2\n---\nBody v1\n",
          to_content: "---\nname: Tea Break Planner\nversion: 0.1.2\n---\nBody v1\n",
          diff_text: "",
          companions_added: [],
          companions_removed: [],
          companions_modified: [],
          companion_diffs: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.startsWith("/api/resources/skills/sk_demo12345678/revisions")) {
      const items = rolledBack
        ? [
            {
              revision_id: "rev3",
              skill_id: "sk_demo12345678",
              version: "0.1.2",
              package_digest: "cccccccc33333333",
              source: "rollback",
              note: "回滚至 v0.1.0",
              created_at: "2026-11-30T07:10:00+00:00",
              is_current: true,
            },
            {
              revision_id: "rev2",
              skill_id: "sk_demo12345678",
              version: "0.1.1",
              package_digest: "bbbbbbbb22222222",
              source: "skill_publish",
              note: "Add caffeine cutoff",
              created_at: "2026-11-30T07:05:00+00:00",
              is_current: false,
            },
            {
              revision_id: "rev1",
              skill_id: "sk_demo12345678",
              version: "0.1.0",
              package_digest: "aaaaaaaa11111111",
              source: "skill_publish",
              note: "Initial release",
              created_at: "2026-11-30T07:00:00+00:00",
              is_current: false,
            },
          ]
        : [
            {
              revision_id: "rev2",
              skill_id: "sk_demo12345678",
              version: "0.1.1",
              package_digest: "bbbbbbbb22222222",
              source: "skill_publish",
              note: "Add caffeine cutoff",
              created_at: "2026-11-30T07:05:00+00:00",
              is_current: true,
            },
            {
              revision_id: "rev1",
              skill_id: "sk_demo12345678",
              version: "0.1.0",
              package_digest: "aaaaaaaa11111111",
              source: "skill_publish",
              note: "Initial release",
              created_at: "2026-11-30T07:00:00+00:00",
              is_current: false,
            },
          ];
      return new Response(
        JSON.stringify({
          skill_id: "sk_demo12345678",
          current_version: rolledBack ? "0.1.2" : "0.1.1",
          current_digest: rolledBack ? "cccccccc33333333" : "bbbbbbbb22222222",
          items,
          total: items.length,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.startsWith("/api/resources/skills/sk_demo12345678/companions")) {
      return new Response(
        JSON.stringify({
          skill_id: "sk_demo12345678",
          path: "scripts/plan.py",
          content: rolledBack ? "print('v1')\n" : "print('v2')\n",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.startsWith("/api/resources/skills/sk_demo12345678")) {
      return new Response(
        JSON.stringify({
          skill_id: "sk_demo12345678",
          name: "Tea Break Planner",
          description: "Plan coffee and tea breaks",
          body: rolledBack ? "Body v1" : "Body v2",
          version: rolledBack ? "0.1.2" : "0.1.1",
          priority: 0,
          forked_from: null,
          layer: "user",
          tags: [],
          triggers: [],
          path: "/skills/user/sk_demo12345678/SKILL.md",
          companions: [{ path: "scripts/plan.py", size: 12 }],
          enabled: true,
          versions: ["0.1.0", "0.1.1"],
          revision_count: rolledBack ? 3 : 2,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    throw new Error(`Unexpected fetch URL: ${url}`);
  });

  const mount = document.createElement("div");
  document.body.appendChild(mount);
  const app = createApp(SkillDetailView);
  app.use(pinia);
  app.use(router);
  app.mount(mount);

  await flushUi();

  // Switch to the Versions tab (count = 2).
  const versionTab = Array.from(mount.querySelectorAll('button[role="tab"]')).find((btn) =>
    btn.textContent?.includes(t("portal.skills.versionHistoryTitle")),
  ) as HTMLButtonElement | undefined;
  expect(versionTab).toBeTruthy();
  expect(versionTab?.textContent).toContain("2");
  versionTab?.click();
  await flushUi();

  // Auto-selects the first non-current revision (rev1) and renders companion changes + inline diff.
  expect(mount.textContent).toContain("v0.1.1");
  expect(mount.textContent).toContain("v0.1.0");
  expect(mount.textContent).toContain("Add caffeine cutoff");
  expect(mount.textContent).toContain("+ references/new.md");
  expect(mount.textContent).toContain("~ scripts/plan.py");
  expect(mount.textContent).toContain("- scripts/old.py");
  expect(mount.textContent).toContain("+print('v2')");

  // Click rollback -> shows inline 2-step confirmation bar -> confirm -> POST rollback & reloads.
  const rollbackBtn = Array.from(mount.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes(t("portal.skills.rollbackAction")),
  ) as HTMLButtonElement | undefined;
  expect(rollbackBtn).toBeTruthy();
  rollbackBtn?.click();
  await flushUi();

  const confirmBtn = Array.from(mount.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes(t("portal.skills.rollbackConfirmButton")),
  ) as HTMLButtonElement | undefined;
  expect(confirmBtn).toBeTruthy();
  confirmBtn?.click();
  await flushUi(24);

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/resources/skills/sk_demo12345678/revisions/rev1/rollback",
    expect.objectContaining({ method: "POST" }),
  );
  expect(mount.textContent).toContain(
    t("portal.skills.rollbackSuccess", { from: "0.1.0", to: "0.1.2" }),
  );
  expect(mount.textContent).toContain("v0.1.2");

  app.unmount();
});
