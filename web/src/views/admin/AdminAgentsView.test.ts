import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminAgentsView from "./AdminAgentsView.vue";
import { formatAgentApiError, type AgentConfig } from "@/composables/useAgents";
import { __resetLocaleForTests, setLocalePreference, t } from "@/i18n";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
}));

vi.mock("@/components/BaseDialog.vue", () => ({
  default: {
    props: ["open", "title", "description", "size"],
    emits: ["close"],
    template: `<div v-if="open" class="mock-dialog"><slot /><div class="mock-footer"><slot name="footer" /></div></div>`,
  },
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const fetchMock = vi.fn();

async function flush() {
  for (let i = 0; i < 12; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

const sampleAgents: AgentConfig[] = [
  {
    agent_id: "atlas",
    name: "Atlas",
    description: "Main agent",
    instructions: "",
    tools: [],
    skills: [],
    category: "main",
    role_kind: "primary",
    approval_policy: "bubble",
    scope: "public",
    model: null,
    thinking_enabled: null,
    thinking_effort: null,
    created_by: null,
    is_active: true,
    created_at: null,
    updated_at: null,
    is_main: true,
  },
  {
    agent_id: "general",
    name: "通用子代理",
    description: "Default worker",
    instructions: "Help the main agent.",
    tools: ["*"],
    skills: [],
    category: "worker",
    role_kind: "generic",
    approval_policy: "bubble",
    scope: "public",
    model: null,
    thinking_enabled: null,
    thinking_effort: null,
    created_by: null,
    is_active: true,
    created_at: null,
    updated_at: null,
    is_main: false,
  },
  {
    agent_id: "legacy_team_row",
    name: "Legacy Team",
    description: "Hidden legacy category",
    instructions: "Legacy",
    tools: [],
    skills: [],
    category: "team_member",
    role_kind: "team_member",
    scope: "public",
    model: null,
    thinking_enabled: null,
    thinking_effort: null,
    created_by: null,
    is_active: true,
    created_at: null,
    updated_at: null,
    is_main: false,
  },
];

function mockDefaultRoutes(overrides?: {
  onCreate?: (body: Record<string, unknown>) => { ok: boolean; status?: number; body: unknown };
  onUpdate?: (
    url: string,
    body: Record<string, unknown>,
  ) => { ok: boolean; status?: number; body: unknown };
}) {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    if (url.startsWith("/api/agents/capabilities/options")) {
      return {
        ok: true,
        json: async () => ({
          tool_groups: [],
          tools: [{ value: "file_read", label: "file_read", description: "Read", source: "builtin" }],
          builtin_names: ["file_read"],
          skills: [],
          mcp_servers: [],
        }),
      };
    }
    if (url.startsWith("/api/auth/llm-models")) {
      return { ok: true, json: async () => ({ items: [] }) };
    }
    if (url.startsWith("/api/agents") && method === "GET") {
      return { ok: true, json: async () => ({ agents: sampleAgents }) };
    }
    if (url === "/api/agents" && method === "POST") {
      const parsed = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      if (overrides?.onCreate) {
        const res = overrides.onCreate(parsed);
        return { ok: res.ok, status: res.status ?? (res.ok ? 201 : 400), json: async () => res.body };
      }
      return {
        ok: true,
        status: 201,
        json: async () => ({ ...sampleAgents[1], agent_id: "new_worker", ...parsed }),
      };
    }
    if (url.startsWith("/api/agents/") && method === "PATCH") {
      const parsed = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      if (overrides?.onUpdate) {
        const res = overrides.onUpdate(url, parsed);
        return { ok: res.ok, status: res.status ?? (res.ok ? 200 : 400), json: async () => res.body };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ ...sampleAgents[1], ...parsed }),
      };
    }
    return { ok: true, json: async () => ({}) };
  });
}

async function mountView() {
  root = document.createElement("div");
  document.body.append(root);
  app = createApp({ render: () => h(AdminAgentsView) });
  app.mount(root);
  await flush();
}

beforeEach(() => {
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  app?.unmount();
  app = null;
  root?.remove();
  root = null;
  vi.unstubAllGlobals();
});

describe("formatAgentApiError", () => {
  it("formats FastAPI 422 detail arrays into readable field messages", () => {
    const formatted = formatAgentApiError(
      {
        detail: [
          {
            loc: ["body", "limits", "max_iterations"],
            msg: "Input should be greater than or equal to 0",
          },
          { loc: ["body", "name"], msg: "String should have at least 1 character" },
        ],
      },
      "Fallback error",
    );
    expect(formatted).toContain("limits.max_iterations: Input should be greater than or equal to 0");
    expect(formatted).toContain("name: String should have at least 1 character");
  });

  it("handles plain string details and falls back cleanly", () => {
    expect(formatAgentApiError({ detail: "forbidden tools: ['delegate']" }, "Fallback")).toBe(
      "forbidden tools: ['delegate']",
    );
    expect(formatAgentApiError(null, "Fallback")).toBe("Fallback");
  });
});

describe("AdminAgentsView", () => {
  it("counts only visible categories in the All tab badge", async () => {
    mockDefaultRoutes();
    await mountView();
    const tabs = [...root!.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    expect(tabs[0].textContent).toContain("2");
  });

  it("omits limits from create and edit payloads", async () => {
    let createdPayload: Record<string, unknown> | null = null;
    let updatedPayload: Record<string, unknown> | null = null;
    mockDefaultRoutes({
      onCreate: (body) => {
        createdPayload = body;
        return { ok: true, body: { ...sampleAgents[1], agent_id: "new_worker", ...body } };
      },
      onUpdate: (_url, body) => {
        updatedPayload = body;
        return { ok: true, body: { ...sampleAgents[1], ...body } };
      },
    });
    await mountView();

    root!.querySelector<HTMLButtonElement>(".create-btn")!.click();
    await flush();

    const dialog = root!.querySelector(".mock-dialog")!;
    const nameInput = dialog.querySelector<HTMLInputElement>(
      `input[placeholder="${t("admin.agents.namePlaceholder")}"]`,
    )!;
    nameInput.value = "Chem Analyst";
    nameInput.dispatchEvent(new Event("input", { bubbles: true }));

    const instrInput = dialog.querySelector<HTMLTextAreaElement>("textarea")!;
    instrInput.value = "Analyze molecules carefully.";
    instrInput.dispatchEvent(new Event("input", { bubbles: true }));

    expect(dialog.querySelectorAll('input[type="number"]')).toHaveLength(0);
    await flush();

    dialog.querySelector<HTMLButtonElement>(".mock-footer .atlas-btn-primary")!.click();
    await flush();

    expect(createdPayload).not.toBeNull();
    expect("limits" in createdPayload!).toBe(false);

    const workerCard = [...root!.querySelectorAll<HTMLElement>(".agent-card")].find((el) =>
      el.textContent?.includes("通用子代理"),
    )!;
    workerCard.click();
    await flush();

    const editDialog = root!.querySelector(".mock-dialog")!;
    expect(editDialog.querySelectorAll('input[type="number"]')).toHaveLength(0);
    await flush();

    editDialog.querySelector<HTMLButtonElement>(".mock-footer .atlas-btn-primary")!.click();
    await flush();

    expect(updatedPayload).not.toBeNull();
    expect("limits" in updatedPayload!).toBe(false);
    expect(updatedPayload!.tools).toEqual(["*"]);
  });

  it("renders inherit tools badge for wildcard workers", async () => {
    mockDefaultRoutes();
    await mountView();
    const workerCard = [...root!.querySelectorAll<HTMLElement>(".agent-card")].find((el) =>
      el.textContent?.includes("通用子代理"),
    )!;
    expect(workerCard.textContent).toContain(t("admin.agents.inheritToolsBadge"));
  });

  it("displays FastAPI 422 validation errors visibly inside the dialog", async () => {
    mockDefaultRoutes({
      onCreate: () => ({
        ok: false,
        status: 422,
        body: {
          detail: [{ loc: ["body", "limits", "max_iterations"], msg: "must be >= 0" }],
        },
      }),
    });
    await mountView();

    root!.querySelector<HTMLButtonElement>(".create-btn")!.click();
    await flush();

    const dialog = root!.querySelector(".mock-dialog")!;
    const nameInput = dialog.querySelector<HTMLInputElement>(
      `input[placeholder="${t("admin.agents.namePlaceholder")}"]`,
    )!;
    nameInput.value = "Broken Worker";
    nameInput.dispatchEvent(new Event("input", { bubbles: true }));

    const instrInput = dialog.querySelector<HTMLTextAreaElement>("textarea")!;
    instrInput.value = "Do work.";
    instrInput.dispatchEvent(new Event("input", { bubbles: true }));
    await flush();

    dialog.querySelector<HTMLButtonElement>(".mock-footer .atlas-btn-primary")!.click();
    await flush();

    const errEl = dialog.querySelector(".err");
    expect(errEl?.textContent).toContain("limits.max_iterations: must be >= 0");
  });

  it("submits optional memory_access ceiling when updated on an agent profile", async () => {
    const updatedPayloads: Array<Record<string, unknown>> = [];
    mockDefaultRoutes({
      onUpdate: (_agentId, body) => {
        updatedPayloads.push(body);
        return {
          ok: true,
          body: { ...sampleAgents[0], ...body },
        };
      },
    });
    await mountView();

    const atlasCard = [...root!.querySelectorAll<HTMLElement>(".agent-card")].find((el) =>
      el.textContent?.includes("Atlas"),
    )!;
    atlasCard.click();
    await flush();

    const dialog = root!.querySelector(".mock-dialog")!;
    const memLabel = [...dialog.querySelectorAll<HTMLLabelElement>("label.field")].find((el) =>
      el.textContent?.includes(t("admin.agents.memoryAccessLabel")),
    )!;
    expect(memLabel).toBeTruthy();
    const selectTrigger = memLabel.querySelector<HTMLButtonElement>("button")!;
    expect(selectTrigger).toBeTruthy();
    selectTrigger.click();
    await flush();
    const roOption = [...document.querySelectorAll<HTMLElement>("[role='option'], button")].find(
      (el) => el.textContent?.includes(t("admin.agents.memoryAccessReadOnly")),
    )!;
    expect(roOption).toBeTruthy();
    roOption.click();
    await flush();
    dialog.querySelector<HTMLButtonElement>(".mock-footer .atlas-btn-primary")!.click();
    await flush();

    expect(updatedPayloads.length).toBe(1);
    expect(updatedPayloads[0].memory_access).toBe("read_only");
  });
});
