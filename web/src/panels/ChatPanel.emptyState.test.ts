import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function message(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "s1", display_content: "", ...partial } as DisplayMessage;
}

beforeEach(() => {
  localStorage.clear();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async () => new Response(JSON.stringify({ activity: "idle" }))),
  );
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
  localStorage.clear();
  __resetLocaleForTests();
});

async function mountPanel(opts: {
  messages?: DisplayMessage[];
  historyLoading?: boolean;
  querying?: boolean;
  readonly?: boolean;
  composerEnabled?: boolean;
  nickname?: string;
} = {}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth1", "admin", null, "admin", opts.nickname ?? "admin");

  const messages = ref<DisplayMessage[]>(opts.messages ?? []);
  const historyLoading = ref(opts.historyLoading ?? false);
  const querying = ref(opts.querying ?? false);
  const modelValue = ref("");

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: modelValue.value,
        "onUpdate:modelValue": (v: string) => {
          modelValue.value = v;
        },
        messages: messages.value,
        pendingPermission: null,
        sessionId: "s1",
        historyLoading: historyLoading.value,
        querying: querying.value,
        readonly: opts.readonly ?? false,
        composerEnabled: opts.composerEnabled ?? true,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return { root, messages, historyLoading, querying, modelValue };
}

describe("ChatPanel empty-session hero state", () => {
  it("centers greeting + lifted composer cleanly without starter pills on a new empty session", async () => {
    const { root: el } = await mountPanel({ nickname: "admin" });

    const section = el.querySelector("section.chat");
    expect(section?.classList.contains("chat--hero-empty")).toBe(true);
    expect(el.querySelector(".chat-hero-aura")?.classList.contains("is-active")).toBe(true);
    expect(el.querySelector(".chat-hero-floor")?.classList.contains("is-active")).toBe(true);
    expect(el.querySelector(".chat-starter")).toBeNull();
    expect(el.querySelector(".composer-glow")).toBeNull();

    const greeting = el.querySelector(".chat-greeting")?.textContent?.trim();
    expect(greeting).toBe("今天想推进哪项研究？ admin");
    expect(el.querySelector(".chat-greeting-name")?.textContent).toBe("admin");
  });

  it("exits hero state and returns composer to bottom when conversation starts", async () => {
    const { root: el, messages, querying } = await mountPanel({ nickname: "admin" });
    const footer = el.querySelector<HTMLElement>("footer.composer")!;
    const animateSpy = vi.fn().mockReturnValue({
      cancel: vi.fn(),
      onfinish: null,
      oncancel: null,
    });
    footer.animate = animateSpy as unknown as HTMLElement["animate"];

    let top = 320;
    vi.spyOn(footer, "getBoundingClientRect").mockImplementation(() => ({
      top,
      bottom: top + 110,
      left: 0,
      right: 768,
      width: 768,
      height: 110,
      x: 0,
      y: top,
      toJSON: () => ({}),
    }));

    // Simulate entering conversation (sending first message)
    top = 320;
    messages.value = [message({ id: "u1", message_type: "user_input", display_content: "Hi" })];
    querying.value = true;
    // After Vue patches layout, composer sits at bottom
    queueMicrotask(() => {
      top = 680;
    });
    await nextTick();
    await nextTick();

    const section = el.querySelector("section.chat");
    expect(section?.classList.contains("chat--hero-empty")).toBe(false);
    expect(el.querySelector(".chat-hero-aura")?.classList.contains("is-active")).toBe(false);
    expect(el.querySelector(".chat-hero-floor")?.classList.contains("is-active")).toBe(false);
    expect(animateSpy).toHaveBeenCalledTimes(1);
  });

  it("stays docked while historyLoading or readonly or composerEnabled is false", async () => {
    const loadingMount = await mountPanel({ historyLoading: true });
    expect(loadingMount.root.querySelector("section.chat")?.classList.contains("chat--hero-empty")).toBe(false);
    app?.unmount();
    root?.remove();

    const readonlyMount = await mountPanel({ readonly: true });
    expect(readonlyMount.root.querySelector("section.chat")?.classList.contains("chat--hero-empty")).toBe(false);
    expect(readonlyMount.root.querySelector(".chat-hero-floor")).toBeNull();
    app?.unmount();
    root?.remove();

    const disabledMount = await mountPanel({ composerEnabled: false });
    expect(disabledMount.root.querySelector("section.chat")?.classList.contains("chat--hero-empty")).toBe(false);
    expect(disabledMount.root.querySelector(".chat-hero-floor")).toBeNull();
  });

  it("renders English heading cleanly when locale switches to en-US", async () => {
    setLocalePreference("en-US");
    const { root: el } = await mountPanel({ nickname: "Alice" });
    expect(el.querySelector(".chat-greeting")?.textContent?.trim()).toBe(
      "What research shall we move forward today? Alice",
    );
  });

  it("teleports subagent detail dialog to body outside .chat isolation context", async () => {
    const { root: el } = await mountPanel({
      messages: [
        message({ id: "u1", message_type: "user_input", display_content: "Run worker" }),
        message({
          id: "tr1",
          message_type: "tool_result",
          tool_name: "call_agent",
          display_content: "Done",
          data: {
            run_id: "run_worker_1",
            agent_id: "worker",
            status: "succeeded",
            details: "Output is 42",
          },
        }),
        message({ id: "a1", message_type: "assistant_response", display_content: "Finished." }),
      ],
    });

    const foldBtn = el.querySelector<HTMLButtonElement>(".process-sum");
    foldBtn?.click();
    await nextTick();

    const card = el.querySelector<HTMLButtonElement>(".subagent-card");
    expect(card).not.toBeNull();
    card!.click();
    await nextTick();

    // Must mount directly on document.body so .chat's isolation: isolate cannot trap it under .pane-head.
    expect(el.querySelector(".dialog-backdrop")).toBeNull();
    const backdrop = document.body.querySelector<HTMLElement>(".dialog-backdrop");
    expect(backdrop).not.toBeNull();
    expect(backdrop?.parentElement).toBe(document.body);
  });

  it("renders separate cards for parallel delegate runs sharing the same agent_id", async () => {
    const { root: el } = await mountPanel({
      messages: [
        message({ id: "u1", message_type: "user_input", display_content: "Run two general workers" }),
        message({
          id: "tr1",
          message_type: "tool_result",
          tool_name: "delegate",
          tool_call_id: "call_1",
          display_content: "1 subagent run(s)",
          data: {
            status: "succeeded",
            subagent_runs: [{ run_id: "run_alpha1", agent_id: "general", status: "succeeded" }],
            details: JSON.stringify({
              run_id: "run_alpha1",
              agent_id: "general",
              status: "succeeded",
              output: "Aspirin: C9H8O4",
            }),
          },
        }),
        message({
          id: "tr2",
          message_type: "tool_result",
          tool_name: "delegate",
          tool_call_id: "call_2",
          display_content: "1 subagent run(s)",
          data: {
            status: "succeeded",
            subagent_runs: [{ run_id: "run_beta2", agent_id: "general", status: "succeeded" }],
            details: JSON.stringify({
              run_id: "run_beta2",
              agent_id: "general",
              status: "succeeded",
              output: "Ibuprofen: C13H18O2",
            }),
          },
        }),
        message({ id: "a1", message_type: "assistant_response", display_content: "Both done." }),
      ],
    });

    const foldBtn = el.querySelector<HTMLButtonElement>(".process-sum");
    foldBtn?.click();
    await nextTick();

    const cards = el.querySelectorAll<HTMLButtonElement>(".subagent-card");
    expect(cards.length).toBe(2);
  });
});
