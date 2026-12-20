import { createPinia, setActivePinia } from "pinia";
import { createApp, defineComponent, h, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/components/FilePanel.vue", () => ({
  default: defineComponent({ name: "FilePanelStub", template: "<div class='file-panel-stub' />" }),
}));
vi.mock("@/panels/PreviewPane.vue", () => ({
  default: defineComponent({ name: "PreviewPaneStub", template: "<div class='preview-pane-stub' />" }),
}));
vi.mock("@/panels/HpcStatusPanel.vue", () => ({
  default: defineComponent({ name: "HpcStatusPanelStub", template: "<div class='hpc-panel-stub' />" }),
}));

import ProjectWorkspaceShell from "./ProjectWorkspaceShell.vue";
import type { ChatSessionItem } from "@/types/session";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function installMatchMedia(matches = false) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

function makeSession(id: string, title: string): ChatSessionItem {
  return {
    id,
    title,
    project_id: "proj-1",
    updated_at: "2026-11-22T08:00:00Z",
    created_at: "2026-11-22T07:00:00Z",
  } as ChatSessionItem;
}

async function mountShell(options?: {
  onCreateSession?: () => void;
  onSelectSession?: (id: string) => void;
  centerOpen?: boolean;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { template: "<div />" } },
      { path: "/projects", component: { template: "<div>projects</div>" } },
    ],
  });
  await router.push("/");
  await router.isReady();

  const sessions = [makeSession("s-1", "外显子20分子对比"), makeSession("s-2", "激酶选择性复核")];
  app = createApp({
    render: () =>
      h(
        ProjectWorkspaceShell,
        {
          username: "alice",
          chatId: "s-1",
          previewPath: null,
          previewContent: "",
          revealPath: null,
          previewLoading: false,
          previewError: "",
          centerOpen: options?.centerOpen ?? false,
          sessions,
          sessionsLoading: false,
          sessionsLoadingMore: false,
          sessionsHasMore: false,
          sessionsCreating: false,
          sessionsError: "",
          labelFor: (s: ChatSessionItem) => s.title || s.id,
          projects: [],
          selectedProjectId: "proj-1",
          projectsLoading: false,
          projectsLoadingMore: false,
          projectsHasMore: false,
          projectsError: "",
          hpcJobs: [],
          hpcJobsLoading: false,
          hpcJobsError: "",
          canCreateSession: true,
          onCreateSession: options?.onCreateSession,
          onSelectSession: options?.onSelectSession,
        },
        {
          chat: () => h("div", { class: "chat-slot-stub" }, "chat body"),
        },
      ),
  });
  app.use(pinia);
  app.use(router);
  app.mount(root);
  await nextTick();
  return root;
}

beforeEach(() => {
  installMatchMedia(false);
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  document.body.innerHTML = "";
  localStorage.clear();
});

describe("ProjectWorkspaceShell", () => {
  it("omits the top-right avatar button and avatar menu", async () => {
    const el = await mountShell();
    expect(el.querySelector(".avatar")).toBeNull();
    expect(document.body.querySelector(".avatar-menu")).toBeNull();
  });

  it("places configbar inside .panes alongside .pane.left and .chat-col so chat starts at the top", async () => {
    const el = await mountShell({ centerOpen: false });
    const panes = el.querySelector(".panes");
    const configbar = el.querySelector(".panes > header.configbar");
    const leftPane = el.querySelector(".panes > section.pane.left");
    const centerPane = el.querySelector(".panes > section.pane.center");
    const chatCol = el.querySelector(".panes > .chat-col");

    expect(panes).not.toBeNull();
    expect(configbar).not.toBeNull();
    expect(leftPane).not.toBeNull();
    expect(centerPane).not.toBeNull();
    expect(chatCol).not.toBeNull();
    expect(configbar?.parentElement).toBe(panes);
    // No top-level header sits outside .panes stealing vertical space from chat/preview.
    expect(el.querySelector(".bench > header.configbar")).toBeNull();
    expect(chatCol?.querySelector(".chat-slot-stub")?.textContent).toBe("chat body");
  });

  it("keeps session switcher and new-session actions working inside the left-column configbar", async () => {
    const onCreateSession = vi.fn();
    const onSelectSession = vi.fn();
    const el = await mountShell({ onCreateSession, onSelectSession });

    const newBtn = el.querySelector(".configbar .new-sess-btn") as HTMLButtonElement | null;
    expect(newBtn).not.toBeNull();
    newBtn?.click();
    expect(onCreateSession).toHaveBeenCalledTimes(1);

    const pill = el.querySelector(".configbar .selpill") as HTMLButtonElement | null;
    expect(pill?.textContent).toContain("外显子20分子对比");
    pill?.click();
    await nextTick();

    const menuItems = Array.from(document.body.querySelectorAll<HTMLButtonElement>(".sess-menu .sess-item"));
    expect(menuItems.length).toBe(2);
    menuItems[1].click();
    await nextTick();
    expect(onSelectSession).toHaveBeenCalledWith("s-2");
  });
});
